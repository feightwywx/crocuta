# Crocuta 博客 Demo

用 Docker Compose 启动 FastAPI 和 PostgreSQL。中台 API 只监听本机，测试库数据保存在 Compose 数据卷中。管理凭证、普通应用授权和执行器配置见 [应用与权限](docs/permissions.md)。

```powershell
$env:CROCUTA_ADMIN_TOKEN = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
docker compose up -d --build --wait
```

浏览器打开 `http://127.0.0.1:8000/docs`，通过 Authorize 输入凭证。如果 8000 已被占用，可以先设置 `$env:CROCUTA_PORT = '8001'`，并替换下面命令里的端口。保存管理凭证供后续启动复用。

## 应用接入

1. 管理员调用 `POST /api/sys_3rdapplist/apps`，提交 `{"name":"我的应用"}`，取得应用 `id` 和 `credential`。凭证只返回一次，请妥善保存。
2. 应用每次请求携带 `Authorization: Bearer <credential>`。在 Swagger 中通过 Authorize 填入该凭证。
3. 调用 `GET /api/sys_permission/resources` 查看可申请的权限及依赖，调用 `GET /api/sys_permission/me` 查看自己已获得的授权。
4. 管理员通过 `POST /api/sys_permission/grants` 授权后，应用即可调用对应能力。自定义 API、MCP 的调用权限与内部 Card 读写权限需要一并授予。授权字段和示例见 [应用与权限](docs/permissions.md)。

## 导入和修改

以下命令把 `drwf.ink` 克隆到 `.demo/site`，从中取 `blog/33.md` 作为导入样本。

```powershell
New-Item -ItemType Directory -Path .demo -Force | Out-Null
if (!(Test-Path .demo/site)) {
    git clone https://github.com/feightwywx/drwf.ink.git .demo/site
}
if (!(Test-Path .demo/33-original.md)) {
    Copy-Item .demo/site/blog/33.md .demo/33-original.md
}
$api = 'http://127.0.0.1:8000'
$headers = @{ Authorization = "Bearer $env:CROCUTA_ADMIN_TOKEN" }
curl.exe --fail-with-body -X PUT -H "Authorization: Bearer $env:CROCUTA_ADMIN_TOKEN" -H 'Content-Type: text/markdown' --data-binary '@.demo/33-original.md' "$api/api/blog/33/import"

$change = @{ title = 'Crocuta demo - updated title' } | ConvertTo-Json
Invoke-RestMethod -Method Patch -Uri "$api/api/blog/33" -Headers $headers -ContentType 'application/json' -Body $change
```

同一文件可重复导入，已编辑的卡片会保留。相同 slug 的原始 Markdown 如果有变化，接口返回 `409`，由用户决定如何处理。

## 运行博客构建 Task

先按 [应用与权限](docs/permissions.md) 创建执行器和博客读取应用，在另一个终端设置两份应用凭证并启动 `scripts/task-runner.ps1`，再触发任务。

```powershell
$api = 'http://127.0.0.1:8000'
$headers = @{ Authorization = "Bearer $env:CROCUTA_ADMIN_TOKEN" }
Invoke-RestMethod "$api/tasks" -Headers $headers
$run = Invoke-RestMethod -Method Post -Uri "$api/tasks/blog-build/runs" -Headers $headers
Invoke-RestMethod "$api/task-runs/$($run.id)" -Headers $headers
```

等状态变为 `succeeded` 后，打开 `artifact` 指向的产物目录，博客页面在其中的 `.next/server/pages/`。任务定义、两种执行类型和状态规则见 [Task 行为](docs/tasks.md)。

MCP 客户端通过 Authorization 请求头携带应用凭证，用 Streamable HTTP 连接 `http://127.0.0.1:8000/mcp`，调用 `read_blog_post`，参数 `slug` 填 `33`。该应用需要工具调用权限和博文读取权限。

用 `docker compose down` 停止 demo，数据卷可在下次启动时继续使用。设计见 [首个博客输出方案](docs/blog-drwf-ink.md)。
