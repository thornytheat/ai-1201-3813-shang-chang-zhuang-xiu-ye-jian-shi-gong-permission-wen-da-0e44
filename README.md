> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 商场装修夜间施工权限问答

商管夜班工程岗在系统中处理施工队换班后追问的夜间装修许可条款。沿用同主体同权限的上一轮语境。许可撤回或工程组换岗后清除旧引文，按区块核对施工时间。系统给出带施工区和当班可见引用的作业许可答复。

## 启动

```sh
docker compose up -d --build
docker compose exec -T app fitoutguide status
docker compose exec -T app fitoutguide demo
docker compose exec -T app pytest -q
```

本机接口 [API 文档](http://localhost:18212/docs)。服务使用一个本地 SQLite 数据库，Docker 卷 `desk-state` 保存发布和业务回执。`demo` 使用临时库执行开库、提交、变更、复查和切换五步，打印 JSON。演示数据的业务时钟为 2030 年 6 月 5 日。

## 操作

```sh
docker compose exec -T app fitoutguide ask-permit --from sample_data/first-clause-request.json --groups clause-desk
docker compose exec -T app fitoutguide history
docker compose exec -T app fitoutguide publish --from sample_data/clause-change-notice.json
docker compose exec -T app fitoutguide switch --generation 1 --cursor 2
```

`publish` 接受 `--from -` 读取标准输入。退出码 2 表示业务字段无法验证，3 表示游标或幂等标记冲突，4 表示输入文件或状态库不可用。JSON 回执的主列表为 `permit_citations`。在已有数据的库中发布时，应先读取 `status` 并更新变更单里的 `expected_cursor`。

多工序装修单在 `ask-permit` 请求里加 `operations` 字段，按整单排程并整单签收。样例：

```sh
docker compose exec -T app fitoutguide publish --from sample_data/fitout-order-sheet.json
docker compose exec -T app fitoutguide ask-permit --from sample_data/fitout-order-request.json --groups clause-desk
```

`fitout-order-sheet.json` 的 `expected_cursor` 假定库中已有开库资料；空库直接发布前请先读 `status`。字段与规则见 [docs/SPEC.md](docs/SPEC.md) 的「多工序装修单」。整单签收用 `record-permit-check --ticket <回执> --choice whole-order --scope loquat-plaza --groups clause-desk`；任一工序依据过期时返回 `send-to-night-supervisor` 并转值班复核。

本地 Python 3.12 也可直接运行 `pip install -r requirements.txt`、`pip install --no-deps -e .`、`fitoutguide seed` 和 `fitoutguide demo`。默认数据库路径 `state/fitoutguide.sqlite`，可用环境变量 `APP_DB` 或 CLI `--db` 指定。

## HTTP 入口

`POST /clause/ask-permit` 接收查询。读取当期回执用 `GET /clause/receipts/{identity}?scope=loquat-plaza`。写操作 `POST /clause/publications` 和 `POST /clause/edition-switch` 需要值班凭据。设置 `.env` 的 `APP_OPERATOR_TOKEN` 及授权组 `APP_OPERATOR_GROUPS` 后重建服务，传 `Authorization: Bearer <值班凭据>`。预览样例所需业务授权组为 `clause-desk`。

匿名查询使用 `public` 主体，只读取公开资料。`APP_READERS_JSON` 可配置令牌到 `subject` 和 `groups` 的映射。权限由服务端映射解析。值班端可固定 `at` 回放业务，普通查询由服务端取当前时间。本地 CLI 由持有数据库文件权限的操作者使用。
