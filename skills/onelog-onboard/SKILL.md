---
name: onelog-onboard
description: 在 Linux 主机上为 OneLog 登记开发者授权的日志来源，将容器、NGINX、宿主机文件、systemd 服务或内核日志纳入同一个主机 Agent，并在地区 Beacon 和中心验收。用于新增机器、增加或修改来源以及排查采集中断。
---

# 接入 OneLog

## 确认机器和来源

先检查本机是否已有 OneLog Agent、机器接入包和来源清单。向用户确认本次采集的 APP、环境、宿主机和实际日志来源。把新增来源合并进现有机器清单。每台机器只运行一套 Agent。现有清单中的其他来源和原数据目录要保留。

| 已确认的日志来源 | 清单写法 | 在源机检查 |
| --- | --- | --- |
| Docker 日志 | `type: docker`，填 `container` | 用 `docker inspect` 核对稳定名称、`json-file` 驱动、日志路径和读取权限 |
| 宿主机文本或 JSON Lines | `type: file`，填 `path` | 确认绝对路径、文件格式、轮转方式、服务账户读取权限 |
| NGINX combined 访问日志 | `type: file`，`format: nginx_access` | 核对实际 `access_log` 路径和 `log_format` |
| NGINX 标准文本错误日志 | `type: file`，`format: nginx_error` | 核对 `error_log` 路径，填写日志所在时区 |
| systemd 服务日志 | `type: journald`，填 `unit` | 核对完整 `.service` 名，确认日志确实写入本机 journal |
| Linux 内核日志 | `type: kernel` | 确认本机 journal 可见内核来源以及用户指定的采集范围 |

为每路设置稳定的 `source_id`。NGINX 的访问和错误日志分开登记。只检查最小样本，先核验通用脱敏是否适用于该来源。额外字段、自定义 NGINX 格式或未支持的日志驱动交给平台确认采集方式。避免改动业务服务配置、全局日志驱动和日志权限范围。

新机器向运维申请一次机器接入包。已有机器只有在新增 APP 或环境超出原授权时才需调整授权。接入包包含 `profile.json` 与机器专用 `tls/`，入口由地区决定。申请时确认允许中心查询地区明细和按规则接收关键副本。控制接入包及机器清单的读取权限。

## 登记和部署

使用当前机器清单，按 [onelog-kit 部署文档](../../README.md) 的结构更新。每项填 `app_id`、`env`、`source_id` 和对应的来源参数。用同一个持久配置目录、数据目录和服务名。机器没有 Docker，或包含 systemd、内核日志时，选原生 Vector。只包含文件和 Docker 日志且 Docker 可用时，可使用 Compose。

运行 `agent/prepare_host.py`，传入机器清单、`--bundle`、`--output` 和所选运行方式。加 `--register` 后脚本通过机器证书直接向地区 Beacon 登记来源，登记相同来源可重试。保持 `source_id` 对应一个 APP、环境与来源类型。确认生成的 Vector 配置可加载，再更新已有 Agent 服务。若机器上还运行旧版单来源 Agent，和运维切换采集，避免同时读取同一份日志。

普通文件和 journal 从增量开始。已运行来源依靠同一个数据目录或卷恢复检查点。Docker 容器重建后，用稳定名称重新生成配置并更新同一个 Agent。镜像或安装包受限时使用平台核验过的 Vector 0.46.1 制品。

## 验收

在用户许可的测试路径写入带唯一标记的无敏感日志，或者和运维约定既有事件的时间。确认机器仅有一个 OneLog Vector，在「跨地明细」或所属地区日志按 `app_id`、`env`、`agent_id`、`source_id` 和标记核验每路。需要验收关键分流时，再查「中心关键日志」。

向用户报告逐来源结果和时间。未发现事件时检查活跃路径或 unit、Agent 日志、机器授权和 Beacon 连通性。分享诊断时只提供必要的元数据，保管好机器私钥。
