# Task 行为

Task 通过中台 API 手动触发。中台负责排队并保存任务定义和运行结果。执行器领取任务后按类型执行 payload。任务通过中台 API 读取卡片，也可以在运行时从 GitHub 等外部来源获取输入。

## 任务定义与 payload

PostgreSQL 的 `sys_task_definition` 表保存任务定义。

| 字段 | 含义 |
| --- | --- |
| `id` | UUID 主键 |
| `key` | 唯一任务标识，用于触发任务 |
| `name`、`description` | 查询时展示的名称和说明 |
| `type` | 执行类型，支持 `dockerfile` 和 `command` |
| `entrypoint` | `command` 的启动参数数组，第一项是可执行程序，其余是参数。对 `dockerfile` 为空 |
| `payload` | ZIP 文件，存为 `bytea`。脚本、依赖清单和任务专用配置放在包里 |

用 `GET /tasks` 查看基本信息，也可以直接查询这些列。

```sql
SELECT id, key, name, description, type, entrypoint
FROM sys_task_definition
ORDER BY key;
```

| 类型 | payload 和启动规则 |
| --- | --- |
| `dockerfile` | ZIP 根目录放 `Dockerfile`。执行器用它构建镜像，启动一次性容器，由镜像的 `ENTRYPOINT` 和 `CMD` 决定启动命令 |
| `command` | 执行器在宿主机的解包目录按 `entrypoint` 直接启动进程，使用执行器账户的权限。脚本可显式指定解释器，例如 `["pwsh", "-NoProfile", "-File", "./run.ps1"]` |

仓库中的 `task_payloads/blog-build` 提供博客任务的初始定义和文件，运行时使用 PostgreSQL 保存的 ZIP。博客任务是 `dockerfile` 类型，由包内的 Dockerfile 安装依赖并启动构建脚本。脚本从 Crocuta 读取文章和关联图片，从 GitHub 下载固定版本的 Astro 站点源码。 [博客输出方案](./blog-drwf-ink.md)

## 触发与查询

| 接口 | 行为 |
| --- | --- |
| `GET /tasks` | 列出任务定义的基本信息 |
| `POST /tasks/{task_key}/runs` | 把一次运行加入队列。返回 `202` 和运行 ID，查询地址在 `Location` 响应头 |
| `GET /task-runs/{run_id}` | 查询运行状态、时间、产物路径和失败原因 |

执行器领取前状态为 `queued`，领取后为 `running`，完成后为 `succeeded` 或 `failed`。同一任务已有排队或运行记录时，再次触发返回 `409`。缺少 payload、类型或 `command` 入口时也返回 `409`。未知任务或运行 ID 返回 `404`。

运行记录保存在 `sys_task_run` 表，`id` 是 UUID 主键，`task_key` 引用任务定义的唯一 `key`。

中台 API 重启时会把仍处于 `running` 的记录标为 `failed`。排队中的记录可继续领取。

## 执行器和产物

先配置管理凭证并启动中台 API，创建并授权执行器和任务读取应用，再在项目目录运行本机执行器。应用创建和授权步骤见 [应用与权限](./permissions.md)。

```powershell
$env:CROCUTA_RUNNER_TOKEN = '<已授权领取与回报任务的应用凭证>'
$env:CROCUTA_TASK_API_TOKEN = '<已授权读取博客的应用凭证>'
pwsh -File ./scripts/task-runner.ps1
```

执行器通过 `CROCUTA_API_URL` 提供中台访问地址，以 `CROCUTA_API_TOKEN` 提供任务读取 API 的应用凭证，通过 `TASK_OUTPUT_DIR` 提供产物目录。对 `dockerfile`，容器内的产物目录是 `/output`，由任务创建并设为可写。对 `command`，执行器预先在宿主机准备该目录。

入口进程成功退出并收集完产物后，`artifact` 返回相对于项目目录的路径 `.demo/builds/<运行 ID>`。博客静态站点位于该目录下的 `dist/`。失败原因见运行记录的 `error`，执行日志见执行器终端。
