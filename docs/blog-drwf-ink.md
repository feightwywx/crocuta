# 首个博客输出：drwf.ink

用 `drwf.ink` 的现有文章跑通第一条输出链路：从仓库的 `blog/` 导入一篇 Markdown，保存为 Crocuta 卡片，再从卡片导出 Markdown，交给站点在本地构建和预览。

## 站点现在怎么读文章

在 [核对的版本 `c23bcbf`](https://github.com/feightwywx/drwf.ink/tree/c23bcbfad5f1307cb32874fab723a2078220ae97/blog) 中，`blog/` 有 17 篇 Markdown。Next.js 在构建时读取 `blog/<slug>.md`，从文件名得到 `/blog/<slug>` 的地址。列表按 `created` 倒序排列，以 `<!-- more -->` 前的正文作为摘要；没有标记时不显示摘要。[文章读取逻辑](https://github.com/feightwywx/drwf.ink/blob/c23bcbfad5f1307cb32874fab723a2078220ae97/utils/blog.ts) · [文章路由](https://github.com/feightwywx/drwf.ink/blob/c23bcbfad5f1307cb32874fab723a2078220ae97/pages/blog/%5Bslug%5D.tsx)

文章元数据放在 YAML front matter，实际样本包含 `title`、`category`、`created`、`modified`、`tags`。站点类型里 `modified` 可省略。样本的日期字符串没有时区，保留原值即可让站点继续按原规则展示和排序。文件名虽然都是数字，`slug` 仍作为字符串处理，保持原文章地址。[站点类型](https://github.com/feightwywx/drwf.ink/blob/c23bcbfad5f1307cb32874fab723a2078220ae97/utils/types.ts) · [真实样本](https://github.com/feightwywx/drwf.ink/blob/c23bcbfad5f1307cb32874fab723a2078220ae97/blog/33.md)

## 怎么跑通

博客任务的 Dockerfile、依赖清单、脚本和卡片格式模块保存在 PostgreSQL 的同一个 ZIP payload 里。任务类型为 `dockerfile`，启动命令由包内 Dockerfile 的 `ENTRYPOINT` 定义。执行器构建镜像并启动任务容器。任务启动后可从 GitHub 下载站点源码。

导入、查询、任务触发和 MCP 调用都需携带已授权的应用凭证。构建脚本使用执行器注入的 `CROCUTA_API_TOKEN` 读取博文，配置见 [应用与权限](./permissions.md)。

1. **导入。** 把站点本地副本中的 `blog/33.md` 作为 UTF-8 Markdown 发给 `PUT /api/blog/33/import`，请求类型为 `text/markdown`。博客模块用 Pydantic 校验 front matter，经中台的 Card API 保存文章和原文件的 SHA-256。同一 `slug` 重复导入相同内容会返回已有卡片，保留其修改。同一 `slug` 导入不同内容会返回 `409`。
2. **输出。** 用 `POST /tasks/blog-build/runs` 触发中台保存的博客构建任务，再用 `GET /task-runs/<运行 ID>` 查询结果。构建容器通过中台的 `GET /api/blog` 取得当前卡片，将 UTF-8 Markdown 写到临时站点副本的 `blog/`，然后调用站点原有的构建脚本。站点生成摘要和页面，原站中未导入的文章仍参与构建。
3. **验收。** 在成功构建的 `.demo/builds/<构建 ID>/.next/server/pages/` 中核对列表和详情。用 `PATCH /api/blog/33` 修改卡片标题，再运行一次 Task，确认列表和 `/blog/33` 详情页都出现新标题。用 `blog/26.md` 核对图片引用。[构建脚本](https://github.com/feightwywx/drwf.ink/blob/c23bcbfad5f1307cb32874fab723a2078220ae97/package.json) · [带图样本](https://github.com/feightwywx/drwf.ink/blob/c23bcbfad5f1307cb32874fab723a2078220ae97/blog/26.md)

## 查询与导出

用 `GET /api/blog` 列出已导入的卡片，用 `GET /api/blog/{slug}` 读取一篇博文。需要单篇 Markdown 时调用 `GET /api/blog/{slug}/export`。MCP 客户端连接 `/mcp` 后可调用 `read_blog_post`，传入对应的 `slug`。

## 预览通过后再接发布

预览通过后，建议先把生成的 Markdown 作为可审阅的 Git 变更交给站点，沿用其构建流程。仓库能确认构建方式，线上部署的实际触发条件留到接入时确认。届时再决定由谁提交、什么操作算发布成功，以及开始日常发文后在哪里编辑文章。

批量导入、新文章的命名和图片托管随实际需求补充。
