# Crocuta Sync

适用于 Obsidian 1.11.4 或更新版本。把 `main.js` 和 `manifest.json` 放到博客库的 `.obsidian/plugins/crocuta-sync/`，在第三方插件中启用 **Crocuta Sync**。插件设置里填写 Crocuta 的地址，并从 Obsidian 的 SecretStorage 选择同步应用凭证。

- 库根目录的 `<slug>.md` 对应一篇文章。新文章需要 YAML 的 `title`、`category`、`created` 和 `tags`。可选字段为 `modified` 和 `cover`。
- 图片放在 `statics/blog/YYYY/MM/文件名`，支持 PNG、JPEG、GIF、WebP 和 AVIF，文件名使用英文、数字、点、连字符或下划线。同步到 Obsidian 时，引用式和行内 Markdown 图片会变成 `![[statics/blog/YYYY/MM/文件名|描述]]`。同步到 Crocuta 时，图片会变成行内 Markdown `![描述](/statics/blog/YYYY/MM/文件名)`。外链图片使用行内 Markdown。插件先同步图片，再同步文章。
- 在命令面板执行 **同步博客文件**。设置里也可启用每分钟自动同步。首次同步只创建缺失的文件；遇到不同版本或一方删除的文件时，插件标记冲突。使用 **解决冲突：上传本地版本** 或 **解决冲突：拉取 Crocuta 版本** 来选择。拉取时的本地副本保存在 `_crocuta-conflicts/`。
- 在命令面板执行 **构建并部署博客**。命令使用 Crocuta 中已同步的版本，触发 `blog-build` 并显示运行结果。要发布刚编辑的内容，先同步并解决冲突。只有启动执行器时指定了 `-BlogPublishRoot`，构建成功后才会切换发布目录。

同步应用需要 `blog` 模块的三个 HTTP 调用权限 `list_sync_files`、`read_sync_file`、`write_sync_file`，以及 `article` 和 `asset` 的 `read`、`create`、`update` Card 权限。插件只向设置的 Crocuta 服务同步匹配上述路径的内容，并在本地保存文件哈希和服务端版本。远端服务使用 HTTPS，本机可用 HTTP。

构建命令复用插件设置中的应用凭证，需要额外授予 `sys_task` 模块的 `trigger_task` 和 `get_task_run` 两项 `http/invoke` 权限。

修改插件源码后，在本目录运行 `npm install` 和 `npm run build` 重新生成 `main.js`。
