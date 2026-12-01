#!/usr/bin/env python3
"""Prepare one Vector Agent for the log sources registered on a Linux host."""

import argparse
import hashlib
import json
import re
import ssl
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from prepare import docker_log_path, history_window, identifier


IMAGE = "timberio/vector:0.46.1-alpine@sha256:ca248fb6b6839d8a02b487a3abe3f612c8f97fe164b7a7ccbf8f795eda0d935d"
BUFFER_SIZE = 536870912
AGENT_DIR = Path(__file__).resolve().parent


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def find_log_file(path):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise ValueError(f"log path must be an absolute regular file: {path}")
    path = path.resolve()
    if any(character in str(path) for character in "*?[]\r\n"):
        raise ValueError(f"log path must be literal: {path}")
    with path.open("rb"):
        pass
    return path


def machine_profile(bundle):
    profile = read_json(bundle / "profile.json")
    identifier(profile["agent_id"])
    endpoint = urlsplit(profile["beacon_url"])
    if (endpoint.scheme != "https" or not endpoint.hostname or not endpoint.port or
            endpoint.username or endpoint.path or endpoint.query or endpoint.fragment):
        raise ValueError(f"invalid Beacon endpoint in {bundle / 'profile.json'}")
    for name in ("ca.crt", "agent.crt", "agent.key"):
        with (bundle / "tls" / name).open("rb"):
            pass
    return profile


def register_sources(profile, bundle, registrations):
    tls = bundle / "tls"
    context = ssl.create_default_context(cafile=str(tls / "ca.crt"))
    context.load_cert_chain(tls / "agent.crt", tls / "agent.key")
    for source_id, registration in registrations.items():
        request = Request(f"{profile['beacon_url']}/v1/sources/{source_id}",
                          data=json.dumps(registration).encode(), method="PUT",
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, context=context, timeout=10):
                pass
        except OSError as error:
            raise ValueError(f"could not register {source_id}: {error}") from error


def add_pipeline(config, name, input_id, identity, sanitizer):
    config["transforms"].update({
        f"{name}_sanitize": {
            "type": "remap", "inputs": [input_id], "drop_on_error": True, "drop_on_abort": True,
            "source": f".onelog = {json.dumps(identity)}\n{sanitizer}",
        },
        f"{name}_multiline": {
            "type": "reduce", "inputs": [f"{name}_sanitize"], "group_by": ["stream"],
            "starts_when": ".stack_continuation != true", "expire_after_ms": 1500,
            "flush_period_ms": 250, "max_events": 32,
            "merge_strategies": {
                "message": "concat_newline", "schema_version": "discard",
                "status": "discard", "latency_ms": "discard",
            },
        },
        f"{name}_public": {
            "type": "remap", "inputs": [f"{name}_multiline"],
            "source": (
                '.message = truncate(string!(.message), limit: 131072, suffix: "[TRUNCATED]")\n'
                "del(.stack_continuation)\ndel(.event_time_end)\ndel(.collected_at_end)"
            ),
        },
    })


def single_sink(address, tls_dir, inputs):
    return {
        "type": "http", "inputs": inputs, "uri": address + "/v1/ingest",
        "compression": "gzip", "encoding": {"codec": "json"}, "framing": {"method": "newline_delimited"},
        "batch": {"max_bytes": 524288}, "request": {"timeout_secs": 45},
        "healthcheck": {"enabled": False}, "acknowledgements": {"enabled": True},
        "tls": {
            "verify_certificate": True, "verify_hostname": True,
            "ca_file": str(tls_dir / "ca.crt"), "crt_file": str(tls_dir / "agent.crt"),
            "key_file": str(tls_dir / "agent.key"),
        },
        "buffer": {"type": "disk", "max_size": BUFFER_SIZE, "when_full": "block"},
    }


def build(manifest_path, output, state_dir, profile, bundle):
    manifest = read_json(manifest_path)
    timezone = manifest.get("timezone", "UTC")
    ZoneInfo(timezone)
    if not manifest.get("sources"):
        raise ValueError("sources must contain at least one registered log source")
    config = {"data_dir": str(state_dir or "/var/lib/vector"), "timezone": timezone,
              "sources": {}, "transforms": {}, "sinks": {}}
    history_file = output / "docker-history.json"
    previous_history = read_json(history_file) if history_file.exists() else {}
    history = {}
    mounts = []
    groups = set()
    seen_inputs = set()
    units = []
    include_kernel = False
    registrations = {}
    outputs = []
    sanitizer = (AGENT_DIR / "sanitize.vrl").read_text(encoding="utf-8")

    for entry in manifest["sources"]:
        identity = {key: identifier(entry[key]) for key in ("app_id", "env", "source_id")}
        identity["agent_id"] = profile["agent_id"]
        source_id = identity["source_id"]
        if source_id in registrations:
            raise ValueError(f"duplicate source ID on this machine: {source_id}")
        name = "log_" + hashlib.sha256(source_id.encode()).hexdigest()[:16]
        kind = entry["type"]
        input_id = name
        if kind in ("journald", "kernel"):
            if state_dir is None:
                raise ValueError("journald sources require native Agent mode")
            if kind == "kernel":
                include_kernel = True
                input_key = ("journal", "kernel")
                condition = '._TRANSPORT == "kernel"'
            else:
                unit = entry["unit"]
                if not re.fullmatch(r"[A-Za-z0-9_.@:\\-]+\.service", unit):
                    raise ValueError(f"use an exact system-level .service unit name: {unit}")
                units.append(unit)
                input_key = ("unit", unit)
                condition = f"._SYSTEMD_UNIT == {json.dumps(unit)}"
            input_id = f"{name}_select"
            config["transforms"][input_id] = {
                "type": "filter", "inputs": ["systemd"], "condition": condition,
            }
            identity["input_format"] = "journald"
        else:
            if kind == "docker":
                log = find_log_file(docker_log_path(entry["container"]))
                identity["input_format"] = "docker_json"
                saved = previous_history.get(name, {})
                window = saved["window"] if saved.get("path") == str(log) else history_window(log)
                identity.update(window)
                history[name] = {"path": str(log), "window": window}
            elif kind == "file":
                log = find_log_file(entry["path"])
                identity["input_format"] = entry.get("format", "file")
                if identity["input_format"] not in ("file", "nginx_access", "nginx_error"):
                    raise ValueError(f"unsupported file format: {identity['input_format']}")
                if identity["input_format"] == "nginx_error" and "timezone" not in manifest:
                    raise ValueError("set the NGINX error log timezone in the host manifest")
            else:
                raise ValueError(f"unsupported source type: {kind}")
            input_key = ("file", log)
            input_dir = log.parent if state_dir else Path("/var/log/onelog") / name
            config["sources"][name] = {
                "type": "file", "include": [str(input_dir / log.name)],
                "read_from": "beginning" if kind == "docker" else "end",
                "fingerprint": {"strategy": "device_and_inode"}, "offset_key": "offset",
                "max_line_bytes": 65536, "glob_minimum_cooldown_ms": 1000,
            }
            if state_dir is None:
                mounts.append(bind_mount(log.parent, input_dir))
                groups.update((log.stat().st_gid, log.parent.stat().st_gid))

        if input_key in seen_inputs:
            raise ValueError(f"the same input was listed more than once: {input_key[1]}")
        seen_inputs.add(input_key)
        registrations[source_id] = {
            "app_id": identity["app_id"], "env": identity["env"],
            "kind": identity["input_format"] if kind == "file" else kind,
        }
        add_pipeline(config, name, input_id, identity, sanitizer)
        outputs.append(f"{name}_public")

    if units or include_kernel:
        matches = {"_TRANSPORT": ["kernel"]} if include_kernel else {}
        config["sources"]["systemd"] = {
            "type": "journald", "include_units": units, "include_matches": matches, "since_now": True,
        }
    tls_dir = bundle / "tls"
    if state_dir is None:
        mounts.append(bind_mount(tls_dir, Path("/tls")))
        tls_dir = Path("/tls")
    config["sinks"]["beacon"] = single_sink(profile["beacon_url"], tls_dir, outputs)
    return config, history, mounts, groups, registrations


def bind_mount(source, target):
    return {"type": "bind", "source": str(source), "target": str(target),
            "read_only": True, "bind": {"create_host_path": False}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--bundle", required=True, type=Path, help="machine profile and TLS directory")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--register", action="store_true", help="register these sources with the regional Beacon")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--native-state-dir", type=Path, help="persistent data directory for native Vector")
    mode.add_argument("--compose", action="store_true", help="use Compose for Docker and file sources")
    args = parser.parse_args()
    output = args.output.resolve()
    state_dir = args.native_state_dir.resolve() if args.native_state_dir else None
    try:
        bundle = args.bundle.resolve()
        profile = machine_profile(bundle)
        config, history, mounts, groups, registrations = build(args.manifest.resolve(), output, state_dir, profile, bundle)
        if args.register:
            register_sources(profile, bundle, registrations)
        output.mkdir(mode=0o700, parents=True, exist_ok=True)
        config_file = output / "vector.json"
        write_json(config_file, config)
        write_json(output / "docker-history.json", history)
        if args.compose:
            write_json(output / "compose.json", {
                "name": "onelog-agent-host",
                "services": {"vector": {
                    "image": "${ONELOG_VECTOR_IMAGE:-" + IMAGE + "}",
                    "command": ["--config", "/etc/onelog/vector.json"],
                    "cpus": "${ONELOG_AGENT_CPUS:-0.2}", "mem_limit": "${ONELOG_AGENT_MEMORY:-256m}",
                    "read_only": True, "security_opt": ["no-new-privileges:true"], "cap_drop": ["ALL"],
                    "group_add": [str(group) for group in sorted(groups - {0})],
                    "volumes": [bind_mount(config_file, "/etc/onelog/vector.json"),
                                "vector-data:/var/lib/vector", *mounts],
                    "restart": "unless-stopped",
                }},
                "volumes": {"vector-data": {}},
            })
    except (argparse.ArgumentTypeError, OSError, KeyError, TypeError, ValueError,
            ZoneInfoNotFoundError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    action = "Registered and prepared" if args.register else "Prepared without registration"
    print(f"{action} {len(registrations)} log sources in {output}")


if __name__ == "__main__":
    main()
