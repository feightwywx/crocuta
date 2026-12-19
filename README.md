# Crocuta

![crocuta_logo](/assets/crocuta_with_text.svg)

Crocuta 是一个个人数据中台（Personal Data Hub）。

个人数据分散在文件、应用和外部服务中。一次查询或产出往往需要手动收集、整理，再交给另一个工具。Crocuta 希望串起“聚合 → 处理 → 产出与分发”，让整理后的数据可以持续复用。

## 设计目标

原则：个人使用、开源和低开销。

Crocuta 设计上面向类似下面的场景：

- 博文：提交 Markdown 后，接入处理和部署发布流程。
- 创作：围绕个人项目管理创作资源。
- 个人记录：汇聚财务、健康等数据，支持查询和分析。
- 家庭资产：家庭资产与物品耗用管理。

## 概念

| 概念 | 作用 | 示例 |
| --- | --- | --- |
| Module（模块） | 在一个 Python 包中组织卡片定义和业务回调，声明 HTTP API 与 MCP 工具 | blog |
| Card Definition（卡片定义） | 声明 Pydantic 模型及其对应的存储表、业务键和数据列 | 博文映射到 `blog_article`，以 `slug` 查询 |
| Card（卡片） | 一条具体的数据记录 | 一篇博文、一笔个人记录 |
| Adapter（数据适配器） | 将外部数据汇聚为特定定义的卡片 | 从来源读取 Markdown 并整理为博文卡片 |
| Hook（钩子） | 让模块在特定时机执行自定义逻辑 | 读取博文前检查应用权限 |
| Task（任务） | 通过中台 API 手动触发，由执行器运行并回报结果 | 构建博客站点 |

## 架构

![Crocuta 项目架构图](/assets/architecture.svg)

## 快速开始

安装并启动 Docker，确保 Docker Compose 可用，本机端口 `4642`（Crocuta）和 `15432`（PostgreSQL）空闲。

drwf.ink 的子模块位于 `crocuta/modules/drwf/`，其中 `blog/` 是博客模块。首次构建前在 Crocuta 根目录执行以下命令。

```sh
git submodule update --init crocuta/modules/drwf
```

Obsidian 同步插件已迁到 drwf.ink 仓库的 `obsidian-plugin/`。

### 数据库连接

默认使用自带的 PostgreSQL 17，首次启动自动建库建表，无需手动填写连接信息。

- **从本机连接**时，在数据库客户端中填写地址 `127.0.0.1`、端口 `15432`，数据库名和用户名均为 `crocuta`，默认密码为 `crocuta-demo`。
- **自定义初始密码**时，在首次启动前修改 `compose.yaml` 中的 `services.db.environment.POSTGRES_PASSWORD`，并同步更新下方 `DATABASE_URL` 中的密码。
- **使用已有数据库**时，在 [compose.yaml](compose.yaml) 的 `services.app.environment.DATABASE_URL` 中填写 `postgresql://用户名:密码@数据库IP:端口/数据库名`。默认的 `db:5432` 是容器间使用的地址。

### 管理凭证与启动

在项目根目录的 `.env` 文件中添加一行 `CROCUTA_ADMIN_TOKEN=你的随机凭证`（至少 32 个字符）。也可以在 PowerShell 7.2 或更高版本中用下面的第一行临时生成凭证。已配置 `.env` 时只执行第二行。

```powershell
$env:CROCUTA_ADMIN_TOKEN = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
docker compose up -d --build --wait
```

启动后打开[http://127.0.0.1:4642/docs](http://127.0.0.1:4642/docs)，点击 **Authorize**，填入 `CROCUTA_ADMIN_TOKEN` 的值。若用 PowerShell 生成，请在同一终端运行 `$env:CROCUTA_ADMIN_TOKEN` 查看并保存，供后续启动复用。

### 博文密码

Markdown 可选字段 `password.pass` 为非空字符串（如 `"0012"`），`password.hint` 为可选提示。两者随文章明文同步和导出，读者在浏览器中即可查看密码及正文。改密或删除 `password` 后重新构建博客生效。

已有数据库升级前停止旧版 API 和执行器、备份数据库，执行 [添加密码列](scripts/add-blog-article-password.sql) 后启动新版服务。重新打包并更新已保存的 blog-build 任务，使其使用新版文章模型。
