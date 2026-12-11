# drwf.ink 博客构建

Crocuta 保存文章、封面路径和图片。构建任务从 Crocuta 导出 Markdown 和图片，再用固定版本的 drwf.ink Astro 代码生成静态站点。

## 导入

1. 将图片原始字节发送到 `PUT /api/blog/assets?path=/statics/blog/YYYY/MM/filename.jpg`，请求类型使用 `application/octet-stream`。响应返回图片 UUID 和站内路径。同路径同内容可重复上传。同路径内容不同返回 `409`。
2. 将 UTF-8 Markdown 发送到 `PUT /api/blog/{slug}/import`，请求类型使用 `text/markdown`。通过重复的 `asset_ids` 查询参数关联图片。封面用 YAML 的 `cover` 字段，正文使用站内图片路径。封面和正文引用同一张图片时提供同一个 ID 即可。
3. 已导入文章可用 `PUT /api/blog/{slug}/assets` 替换资源清单。请求体是 UUID 数组。重复导入同一 slug 时，比较解析后的文章元数据和正文。与当前记录相同则返回已有文章，不同则返回 `409`。已关联的图片 ID 不参与比较，也不会被重复导入覆盖。

文章的 `asset_ids` 是 PostgreSQL 的 `uuid[]`。图片保存在 `blog_assets`，其中 `path` 唯一，`data` 使用 `bytea`。Astro 根据正文中第一个 `<!--more-->` 或 `<!-- more -->` 标记生成列表摘要。

## 构建

任务从 `GET /api/blog` 读取文章，再从 `GET /api/blog/assets/{asset_id}` 下载去重后的图片。下载响应的 `X-Blog-Asset-Path` 给出站内路径。任务写入临时工作区的 `blog/` 和 `public/statics/blog/`，将 Astro 的 `dist/` 保存到任务产物。

执行器应用需要 `blog` 模块的 `list_posts`、`read_asset` HTTP 调用权限和 `article/read`、`asset/read` Card 权限。上传应用还需要 `put_asset` 调用权限以及 `asset/create` 和 `asset/read`。授权方式见 [应用与权限](./permissions.md)。

用 `POST /tasks/blog-build/runs` 触发任务，再用 `GET /task-runs/{id}` 查看结果。用 `/blog/71` 核对封面、正文图片和预览。用含摘要标记的文章核对列表摘要。
