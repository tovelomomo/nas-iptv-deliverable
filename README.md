# NAS IPTV / VOD 订阅系统

一套可自建的直播、点播与影视仓订阅服务。仓库自带一份**已测活资源池快照**，默认不调用 AI、不做新的联网搜源；未配置公网隧道时，启动后会在本地生成订阅文件。

## 交付内容

- `seed/`：资源池快照，包含 430 个启用的公开源、63 个已通过结果验收的插件、9 个插件 JAR、已发布直播/点播/体育目录。
- `iptv/`：Flask 后台、公开订阅接口、测活 worker。
- `tools/`：种子导入、本地订阅导出、插件池、Android/JS/PY 运行器、自检与清理脚本。
- `tests/`：49 项单元测试。
- `compose.yaml`：三容器部署：admin、public、worker。
- `.env.example`：AI 与隧道配置项。

资源池快照用于冷启动。容器首次启动时自动把 `seed/` 写入 `data/published/`，并把公开源导入 SQLite；已存在的数据不会被覆盖。

## 快速部署

要求：Docker 20+、Docker Compose v2、可写磁盘目录。

```sh
git clone <你的仓库地址>.git nas-iptv
cd nas-iptv
cp .env.example .env
docker compose up -d --build
```

默认端口：

- 后台：`http://<主机>:18880/`
- 公开订阅：`http://<主机>:18881/tvbox.json`
- 本地导出目录：`data/local/`

不要用公网直接暴露后台端口。后台只应在内网或反向代理后访问。

## 配置

全部配置在 `.env`：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `IPTV_BIND` | `0.0.0.0` | 容器端口映射地址 |
| `IPTV_ADMIN_PORT` | `18880` | 后台端口 |
| `IPTV_PUBLIC_PORT` | `18881` | 公开订阅端口 |
| `AI_ENABLED` | `0` | `1` 才启用 AI 搜源 |
| `DEEPSEEK_API_KEY` | 空 | AI 密钥；留空则不联网检索 |
| `DEEPSEEK_MODEL` | `deepseek-flash` | AI 模型 |
| `DEEPSEEK_SEARCH_URL` | DeepSeek 搜索接口 | 可替换兼容接口 |
| `DEEPSEEK_CHAT_URL` | DeepSeek 对话接口 | 可替换兼容接口 |
| `PUBLIC_BASE_URL` | 空 | 隧道公网前缀，例如 `https://tv.example.com` |
| `LOCAL_BASE_URL` | `http://127.0.0.1:18881` | 无隧道时本地文件的地址前缀 |

### AI

默认关闭。只有同时满足：

```env
AI_ENABLED=1
DEEPSEEK_API_KEY=<你的密钥>
```

才会执行联网检索。任一为空都会跳过搜源，只处理资源池。不要提交 `.env`。

### 隧道

配置 `PUBLIC_BASE_URL` 后，订阅 JSON/TXT/M3U 里的相对地址会拼成公网地址：

```env
PUBLIC_BASE_URL=https://tv.example.com
```

未配置隧道时，容器启动会调用 `tools/export_local.py`，在 `data/local/` 生成：

```text
tvbox.json
yingshicang.json
yingshicang-vod.json
live.txt
live.m3u
README.txt
```

这些文件使用 `LOCAL_BASE_URL` 作为地址前缀，可直接复制到本机或局域网服务使用。

手动重新导出：

```sh
python3 tools/export_local.py
# 或指定目录
python3 tools/export_local.py --out /path/to/local
```

## 定时计划

北京时间：

- 每天 03:00：AI 搜源；AI 关闭时只返回禁用状态，不联网检索。
- 每天 07:00：更新资源池、直播、点播和插件测活。
- 每 30 分钟：体育赛事刷新。

插件测活由 `tools/plugin_pool.py` 执行。需要宿主机定时消费队列时：

```sh
python3 tools/install_plugin_queue.py --install
```

该命令写入当前用户 crontab，每分钟检查一次插件队列。不需要插件测活时可不装。

## 检索性能

点播搜索只等待预算内已返回的源，默认 4 秒。后台“配置规则”里的“点播搜索等待秒数”可调，范围 2～12 秒。同一关键词结果缓存 10 分钟，重复搜索直接返回缓存。插件站点按“名称 + API + 扩展”去重，同名同 API 的不同 JAR 包装只保留一个。

## 资源池

`seed/sources.json` 保存启用的公开源及最近验证时间。  
`seed/catalog.json` 保存已发布的直播与点播目录。  
`seed/plugin-results.json`、`seed/plugin-review.json` 保存插件测活和发布验收结果。  
`seed/plugin-assets/` 保存已通过插件依赖的 JAR。

首次导入：

```sh
python3 tools/seed_data.py
```

脚本幂等；不会删除 `data/` 里已有内容。强制刷新种子文件：

```sh
python3 tools/seed_data.py --force
```

## 本地运行

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python3 tools/seed_data.py
python3 tools/export_local.py
python3 -m unittest discover -s tests -v
```

启动服务：

```sh
IPTV_ROLE=admin gunicorn -b 0.0.0.0:18880 iptv.web:app
IPTV_ROLE=public gunicorn -b 0.0.0.0:18881 iptv.web:app
python3 -m iptv.worker
```

Windows 不支持插件运行器的 Bash/Docker 调用；Web 与基础测活可在 Python 环境运行。

## 数据目录

```text
data/
├── iptv.db                 # SQLite：来源、任务、设置
├── published/              # 当前发布结果
│   └── plugin-assets/      # 插件 JAR
└── local/                  # 无隧道时生成的本地订阅文件
```

迁移或备份时复制整个 `data/` 与 `.env`。项目清理工具默认只预览：

```sh
python3 tools/cleanup_project.py
python3 tools/cleanup_project.py --apply
```

## 说明

- 测活是阶段性快照，不代表源站长期可用；电视端网络、地区限制与客户端兼容性仍需实机验证。
- 插件发布采用播放、搜索、分类三项检测；HTTP 兜底会明确标记为“播放未解码”。
- 自动黑名单不作为发布兜底，只保留人工名称封禁。
- 通过项超过 20 条时剔除 15～20 秒慢线；任何超过 20 秒的线路都不发布。
- 本项目只读取公开资源地址，不提供或转播受版权保护内容。
