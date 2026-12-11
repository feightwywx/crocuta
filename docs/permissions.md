# 应用与权限

中台加载 `sys_3rdapplist` 和 `sys_permission`。前者管理访问中台的应用及其凭证，后者保存授权。模块通过中台的 Card API 读写应用和授权记录，数据库表的主键均为 UUID。

## 启动与管理身份

启动前设置至少 32 个字符的随机管理凭证。Compose 从环境变量读取它。

```powershell
$env:CROCUTA_ADMIN_TOKEN = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
docker compose up -d --build --wait
$api = 'http://127.0.0.1:8000'
$admin = @{ Authorization = "Bearer $env:CROCUTA_ADMIN_TOKEN" }
```

在部署配置中保存该凭证，后续启动复用。设置新值并重启会替换管理凭证。

Swagger UI 位于 `/docs`，点击 Authorize 后输入凭证。文档、OpenAPI 和 `/health` 可直接访问。业务 HTTP API 和 `/mcp` 要求每次请求携带 `Authorization: Bearer <凭证>`。无效凭证返回 `401`，缺少操作权限返回 `403`。

## 创建应用与授权

```powershell
$reader = Invoke-RestMethod "$api/api/sys_3rdapplist/apps" -Method Post -Headers $admin -ContentType 'application/json' -Body '{"name":"博客读取应用"}'

$permission = @{
    app_id = $reader.id
    module_id = 'blog'
    kind = 'card'
    resource = 'article'
    action = 'read'
} | ConvertTo-Json
$grant = Invoke-RestMethod "$api/api/sys_permission/grants" -Method Post -Headers $admin -ContentType 'application/json' -Body $permission

$readerHeaders = @{ Authorization = "Bearer $($reader.credential)" }
Invoke-RestMethod "$api/api/blog/cards/article" -Headers $readerHeaders
```

应用凭证只在创建和重置时返回，数据库保存 SHA-256 摘要。应用列表只返回 ID、名称和启用状态。

| 接口 | 用途 |
| --- | --- |
| `GET /api/sys_3rdapplist/apps` | 查看应用 |
| `POST /api/sys_3rdapplist/apps` | 创建应用，返回一次明文凭证 |
| `PATCH /api/sys_3rdapplist/apps/{id}` | 修改名称或启用状态 |
| `POST /api/sys_3rdapplist/apps/{id}/credential` | 轮换凭证，旧凭证立即失效 |
| `GET /api/sys_permission/resources` | 已认证应用查看可申请的权限目录 |
| `GET /api/sys_permission/me` | 已认证应用查看自己的身份与授权 |
| `GET /api/sys_permission/grants` | 查看授权及授权记录 UUID |
| `POST /api/sys_permission/grants` | 按资源和操作授权，重复提交返回已有记录 |
| `DELETE /api/sys_permission/grants/{id}` | 撤销授权 |

应用维护和全局授权管理 API 只接受管理身份。普通应用即使被授予同名接口的调用权限，也无法修改应用或授权。权限目录和自己的授权列表可在认证后直接查询。

## 第三方开发者查看权限

取得应用凭证后，即可调用权限目录和自己的授权列表，无需额外授权。

```powershell
$application = @{ Authorization = 'Bearer <自己的应用凭证>' }
Invoke-RestMethod "$api/api/sys_permission/resources" -Headers $application
Invoke-RestMethod "$api/api/sys_permission/me" -Headers $application
```

权限目录从当前模块的注册声明生成，包含模块 ID、资源类型、资源名、操作、说明、HTTP 方法和路径。`requires` 列出自定义 API 或 MCP 所需的 Card 权限。例如 `blog/get_post/invoke` 对应 `GET /api/blog/{slug}`，同时列出 `blog/article/read`。

`grantable` 为 true 的条目可交给管理员申请授权。普通应用看到的目录排除了管理专用能力。目录接口和 `me` 自身标记为已认证即可访问。

`me` 返回当前应用 UUID 和自己的授权记录。授权记录平铺返回 `id`、`app_id`、`module_id`、`kind`、`resource`、`action`，供开发者与目录对照。目录中的权限需要管理员实际授予后才能使用，`me` 只展示当前应用的记录。

## 存储结构

| 表 | 列 |
| --- | --- |
| `sys_app_registry` | `id uuid`、`name text`、`enabled boolean`、`credential_hash text` |
| `sys_app_permission` | `id uuid`、`app_id uuid`、`module_id text`、`kind text`、`resource text`、`action text` |
| `blog_article` | `id uuid`、`slug text`、`title text`、`category text`、`created timestamptz`、`modified timestamptz`、`tags text[]`、`cover text`、`content text`、`asset_ids uuid[]` |
| `blog_comment` | `id uuid`、`post_slug text`、`parent_id uuid`、`display_name text`、`email text`、`website text`、`body text`、`created timestamptz`、`modified timestamptz` |

博客文章和评论的时间点存为 PostgreSQL 的 `timestamptz`，API 以 UTC 返回。评论 API 以 `created` 返回创建时间。两张表的 `modified` 均可为空。旧文章时间、日期输入及无时区的文章输入按 UTC+08:00 解释，只给日期时取当地零点。Markdown 导出沿用站点的 UTC+08:00 日期格式。

授权表在 `app_id, module_id, kind, resource, action` 上设联合唯一约束，重复授权返回同一记录。应用 UUID、凭证摘要和授权记录 UUID 在旧库迁移时保留。

## 资源和操作

一条授权由应用 UUID、模块 ID、资源类型、资源名称和操作组成。当前粒度到卡片类型，Card 的列表和单条查询共用 `read`。

| 类型 | 模块与资源示例 | 操作 |
| --- | --- | --- |
| `card` | `blog` / `article` | `create`、`read`、`update`、`delete` |
| `http` | `blog` / `list_posts` | `invoke` |
| `mcp` | `blog` / `read_blog_post` | `invoke` |

自定义 HTTP API 的资源名称是注册回调的函数名，MCP 的资源名称是注册的工具名。以资源清单为准。

调用自定义 API 或 MCP 工具时，先检查 `invoke`，回调执行卡片读写时再检查对应的 Card 权限。例如，`GET /api/blog` 需要 `http/list_posts/invoke` 和 `card/article/read`。导入需要 `http/import_post/invoke` 和 `card/article/create`，重复导入返回已有卡片时还需要 `read`。

应用停用、凭证轮换和授权撤销会在后续请求生效。MCP 的工具列表按应用过滤，已知名称的直接调用仍会检查权限。同一 MCP 会话切换凭证时，按每个 HTTP 请求的应用身份执行。当前 MCP 客户端需支持配置固定的 Authorization 请求头。

## 标准 Card 接口

模块给卡片定义设置名称，默认生成下列接口。博客文章的名称是 `article`。

| 接口 | 权限 |
| --- | --- |
| `POST /api/blog/cards/article` | `create` |
| `GET /api/blog/cards/article` | `read` |
| `GET /api/blog/cards/article/{id}` | `read` |
| `PATCH /api/blog/cards/article/{id}` | `update` |
| `DELETE /api/blog/cards/article/{id}` | `delete` |

创建和修改的字段来自模块声明的 Pydantic 记录模型，Swagger 展示创建、局部更新和返回值的模型。PATCH 中的字段可省略，传入值按原卡片模型校验。标准 Card 响应将 UUID `id` 与业务字段平铺返回，PATCH 直接提交要修改的字段，例如 `{"title":"新标题"}`。模块用 `cards.patch(key, changes)` 局部修改业务字段。

更新在事务内锁定记录并校验修改结果。失败会回滚。数据库已有表直接使用，缺表时执行 `CREATE TABLE IF NOT EXISTS`。

升级时先停止旧版 API 和执行器并备份数据库。新版 API 启动时在同一个事务内原地改名、拆分旧版 JSON 列、转换旧版博客日期、删除 `blog_article.source_sha256` 列并初始化存储。也可在启动前用新版 app 镜像运行 `python -m crocuta.migrations.flat_cards`，单独执行表名和卡片数据迁移。迁移可重复执行。若新旧表名同时存在，迁移会回滚并报告冲突的表。

## 钩子

中台先加载所有模块，收集其声明与钩子，再注册接口。

| 钩子 | 触发时机 |
| --- | --- |
| `definition_registered` | Card、HTTP 或 MCP 声明注册时，可据此生成标准接口或扩展资源登记 |
| `request_context` | 解析每次请求中的应用凭证 |
| `before_operation` | 进入接口回调或执行 Card 操作之前 |

模块通过 `module.hooks.on(...)` 注册回调。权限钩子拒绝时直接抛异常，终止本次操作。中台提供限定用途的内部上下文，供认证与权限查询读取自己的记录。外部请求无法指定该上下文。

## 任务调用

当前任务接口继续使用 `/tasks`、`/task-runs/{id}` 和 `/_runner/*`，权限资源归在 `sys_task` 下。

| 资源 | 权限 |
| --- | --- |
| `list_tasks`、`trigger_task`、`get_task_run` | 分别授予 `http/invoke` |
| `claim_run`、`finish_run` | 授予执行器应用的 `http/invoke` |

运行执行器前，创建一个执行器应用，授予 `sys_task/claim_run` 和 `sys_task/finish_run`；创建一个博客读取应用，授予 `blog/list_posts` 的调用权限和 `blog/article` 的读取权限。仍使用上面的授权接口，只需替换模块、类型、资源和操作。

```powershell
$env:CROCUTA_RUNNER_TOKEN = '<执行器应用凭证>'
$env:CROCUTA_TASK_API_TOKEN = '<博客读取应用凭证>'
pwsh -File ./scripts/task-runner.ps1
```

执行器将第二个凭证以 `CROCUTA_API_TOKEN` 注入 Docker 或 command 任务。博客脚本用它请求 `GET /api/blog`。已有 demo ZIP 在初始化时补上请求凭证的代码，保留其余文件。

## 验证

在独立的测试库和 API 上，用其容器环境执行 `tests/test_permissions.py`，显式设置 `CROCUTA_TEST_URL` 为测试 API 地址。测试会创建临时应用、授权和博文，验证标准 CRUD、自定义 HTTP、真实 MCP 客户端、撤权、凭证轮换及并发请求的身份隔离。
