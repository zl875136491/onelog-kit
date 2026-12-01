# OneLog 主机采集

一台机器运行一个 Vector、一份来源清单和一个持久数据目录。Agent 在本机解析、脱敏和打标，经一个压缩的 mTLS 通道上报所属地区 Beacon。新增来源只更新同一份配置。

把 [接入 Skill](skills/onelog-onboard/SKILL.md) 的 GitHub 链接和目标机器、地区、应用、环境、采集范围交给 Agent。部署时让它从同一个仓库版本读取本页和 `agent/` 下的配置生成脚本。

## 机器、接入包和清单

机器只需在运维侧开通一次。接入包中有 `profile.json` 和 `tls/`，应放在权限受限的持久目录。准备脚本使用 Python 3.9+ 及系统时区数据库。来源清单仅包括开发者确认采集的内容。以下示例可按主机实际情况删减。

```json
{
  "timezone": "Asia/Shanghai",
  "sources": [
    {"app_id":"APP-aaa","env":"test","source_id":"api","type":"docker","container":"aaa-api-1"},
    {"app_id":"APP-aaa","env":"test","source_id":"worker","type":"journald","unit":"aaa-worker.service"},
    {"app_id":"APP-aaa","env":"test","source_id":"batch","type":"file","path":"/var/log/aaa/batch.log"},
    {"app_id":"gateway","env":"test","source_id":"nginx-access","type":"file","format":"nginx_access","path":"/var/log/nginx/access.log"},
    {"app_id":"gateway","env":"test","source_id":"nginx-error","type":"file","format":"nginx_error","path":"/var/log/nginx/error.log"},
    {"app_id":"host-platform","env":"test","source_id":"kernel","type":"kernel"}
  ]
}
```

机器内的 `source_id` 唯一。相同来源登记可重复执行，APP、环境或类型变化时应分配新 ID。普通文件可含逐行文本或 JSON Lines。NGINX 适配默认 HTTP combined access 和常见标准文本 error，结构化提取时间、状态或级别，访问记录只保留请求方法、无查询串的路径和状态。自定义格式需先验证样本。systemd 采集精确的系统级服务名，内核日志选择 journal 的 kernel transport。

Docker 首次回读最近 1 小时且至多 10,000 行。其他文件和 journal 第一次从当前末尾开始。Agent 正常运行时，文件重命名并创建新文件后继续读新旧活跃文件，重启时依赖已有检查点。首次启动前与停机期间已经轮转离开采集路径的历史日志需要按实际留存情况回补。

## 原生 Vector

含 journal 或内核来源的机器用原生 Linux Vector 0.46.1。用实际运行账户确认能读取已登记的文件、机器证书、配置和 journal，并可写持久数据目录。创建专用 `onelog` 账户和所需的文件权限。Docker 采集准备阶段需能查询指定容器并读取日志文件。

```sh
python3 agent/prepare_host.py /etc/onelog/sources.json \
  --bundle /etc/onelog/bundle --output /etc/onelog/host \
  --native-state-dir /var/lib/onelog --register
vector validate --no-environment /etc/onelog/host/vector.json
```

[systemd 单元模板](agent/onelog-agent.service) 要求 Vector 路径为 `/usr/bin/vector`。保证配置与接入包可由服务账户读取，私钥权限限制在该账户与管理员。安装模板至 `/etc/systemd/system/onelog-agent.service`，运行 `systemctl daemon-reload` 和 `systemctl enable --now onelog-agent`。更新来源时重新生成并验证，然后执行 `systemctl restart onelog-agent`。只在本机无 journal 来源时，才可从单元中省略 `systemd-journal` 组。

## Compose

仅包含 Docker 和文件来源时可使用 Compose。脚本为日志目录生成只读挂载，并通过固定项目使用同一持久卷。

```sh
python3 agent/prepare_host.py /etc/onelog/sources.json \
  --bundle /etc/onelog/bundle --output /etc/onelog/host --compose --register
docker compose -f /etc/onelog/host/compose.json config --quiet
docker compose -f /etc/onelog/host/compose.json up -d --force-recreate
```

Compose 挂载的单文件在重新生成后通过重建采集器加载。业务容器无需重建。镜像下载受限时，可用 `ONELOG_VECTOR_IMAGE` 指定同版本平台核验过的镜像，并加 `--pull never`。部署使用默认 CPU 0.2 核、内存 256 MiB 与单个 512 MiB Agent 磁盘队列，按主机实际总量验收。

## 验证与中断恢复

在 Grafana 的地区明细或「跨地明细」按应用、环境、`agent_id`、`source_id` 和已知事件查询。Docker 容器重建更换日志目录后，按稳定名称重新生成并应用配置。停止采集保留原数据目录，确认积压处理完毕再撤销来源或机器授权。
