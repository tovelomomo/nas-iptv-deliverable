# 视线 · 飞牛 IPTV 与点播订阅

## 主要功能

- 生成 TVBox / 影视仓兼容配置，提供直播、体育赛事和点播入口。
- 后台管理来源、关键词、频道编排和发布结果。
- 定时搜源、测活、发布，支持标准 CMS、JS/Python 和 JAR 插件。
- 订阅默认生成本地地址；配置 `PUBLIC_BASE_URL` 后同时提供在线源和本地源。

### 体育直播

- 自动采集正在进行的体育赛事，多来源合并去重，实测首帧延迟与分片速率后择优排序。
- 赛事按分组（如「其他体育」「NBA」）注入直播列表，随 `/live.txt` 一并下发；每 30 分钟自动刷新，已结束赛事自动淘汰。
- 播放入口为 `/sports/<key>.m3u8`，签名转发并支持上游失效时回退最近测速通过的线路。
- 后台「频道编排」页提供只读体育节目列表，展示场次、线路数、来源、首帧、速率、清晰度与开赛时间，不可编辑。

### 订阅总览

![订阅总览](docs/images/dashboard.png)

### 频道编排

![频道编排](docs/images/lineup.png)

### 插件检测

![插件检测](docs/images/plugins.png)

### 点播片库

![点播片库](docs/images/movies.png)

## 部署

环境要求：Docker、Docker Compose、Python 3。

进入项目目录并准备配置：

```sh
cd /path/to/nas-iptv
cp .env.example .env
chmod 600 .env
```

按实际环境编辑 `.env`：

```env
IPTV_BIND=0.0.0.0
IPTV_ADMIN_PORT=18880
IPTV_PUBLIC_PORT=18881

LOCAL_BASE_URL=http://<NAS_IP>:18881
PUBLIC_BASE_URL=

AI_ENABLED=0
DEEPSEEK_API_KEY=
```

`PUBLIC_BASE_URL` 留空时只生成本地订阅；配置后同时生成在线源和本地源。密钥只放在 `.env`，不要提交到仓库。

构建并启动：

```sh
docker compose build admin
docker build -t iptv-plugin-probe:local -f tools/plugin-runtime/Dockerfile .
docker compose up -d
python3 tools/install_plugin_queue.py --install
```

部署后访问：

```text
后台：http://<NAS_IP>:18880/
影视仓：http://<NAS_IP>:18881/yingshicang.json
TVBox：http://<NAS_IP>:18881/tvbox.json
直播：http://<NAS_IP>:18881/live.txt
```

常用维护：

```sh
docker compose logs -f
docker compose down
docker compose up -d
python3 -m unittest discover -s tests
```

## 免责声明

本项目仅提供订阅聚合与播放管理技术工具，不内置、不存储、不分发任何影视内容或资源地址。

使用者自行添加、导入或访问第三方来源，应自行确认其合法性并遵守所在地区法律法规及平台协议。项目按“现状”提供，不保证任何来源长期可用，也不对因使用本项目或第三方内容产生的任何风险、损失或法律责任负责。
