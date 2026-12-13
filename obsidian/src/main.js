const { FuzzySuggestModal, Notice, Plugin, PluginSettingTab, SecretComponent, Setting, requestUrl } = require("obsidian");
const { IMAGE, legacyMarkdownForServer, markdownBeforeReferenceCleanup, markdownForServer, markdownForVault } = require("./image-links");

const ARTICLE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.md$/;
const VALID_REVISION = /^[0-9a-f]{64}$/;
const RUN_ID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const SYNC_FILES = "/api/blog/obsidian/files";
const encoder = new TextEncoder();
const decoder = new TextDecoder();
const DEFAULTS = { server: "http://127.0.0.1:8000", secret: "", auto: false, baseline: {} };

class Conflict extends Error {}

function isManaged(path) {
    return ARTICLE.test(path) || IMAGE.test(path);
}

async function hash(data) {
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
    return Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("");
}

function plan(local, remote, baseline) {
    if (!local && !remote) return "forget";
    if (local && remote && local === remote) return "match";
    if (!baseline) return local && remote ? "conflict" : local ? "push" : "pull";
    if (!local || !remote) return "conflict";
    if (local === baseline.local) return remote === baseline.remote ? "match" : "pull";
    return remote === baseline.remote ? "push" : "conflict";
}

function endpoint(server) {
    const url = new URL(server);
    const loopback = ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname);
    if ((url.protocol !== "https:" && !(loopback && url.protocol === "http:")) ||
        url.username || url.password || url.search || url.hash) {
        throw new Error("请输入 HTTPS 地址，或者本机的 HTTP 地址");
    }
    return url.href.replace(/\/+$/, "");
}

class CrocutaClient {
    constructor(origin, secret) {
        this.origin = origin;
        this.secret = secret;
    }

    async request(method, path, options = {}) {
        const { headers, ...rest } = options;
        const response = await requestUrl({
            url: this.origin + path, method, throw: false, ...rest,
            headers: { Authorization: "Bearer " + this.secret, ...headers },
        });
        if (response.status === 412) throw new Conflict("远端版本已变化，请重新同步");
        if (response.status < 200 || response.status >= 300) {
            let detail;
            if ([409, 422].includes(response.status)) {
                try { detail = response.json?.detail; } catch { /* The proxy may return a plain-text error. */ }
            }
            const error = new Error(typeof detail === "string" ? detail : "Crocuta 返回 HTTP " + response.status);
            error.status = response.status;
            throw error;
        }
        return response;
    }

    async list() {
        const { json } = await this.request("GET", SYNC_FILES);
        if (!Array.isArray(json) || json.some(file => !isManaged(file.path) || !VALID_REVISION.test(file.revision))) {
            throw new Error("Crocuta 返回了无法识别的文件清单");
        }
        return new Map(json.map(file => [file.path, file.revision]));
    }

    async download(path, expected) {
        const response = await this.request("GET", this.fileUrl(path));
        if (await hash(response.arrayBuffer) !== expected) throw new Conflict("下载时远端文件已变化");
        return response.arrayBuffer;
    }

    async upload(path, data, expected) {
        const headers = expected ? { "If-Match": '"' + expected + '"' } : { "If-None-Match": "*" };
        const response = await this.request("PUT", this.fileUrl(path), { contentType: "application/octet-stream", body: data, headers });
        return response.json.revision;
    }

    fileUrl(path) {
        return SYNC_FILES + "/" + path.split("/").map(encodeURIComponent).join("/");
    }

    async startBlogBuild() {
        const { json } = await this.request("POST", "/tasks/blog-build/runs");
        if (json?.status !== "queued" || !RUN_ID.test(json.id)) {
            throw new Error("Crocuta 返回了无法识别的任务记录");
        }
        return json.id;
    }

    async getTaskRun(id) {
        const { json } = await this.request("GET", "/task-runs/" + id);
        return json;
    }
}

class SyncSettings extends PluginSettingTab {
    constructor(plugin) {
        super(plugin.app, plugin);
        this.plugin = plugin;
    }

    display() {
        const { containerEl, plugin } = this;
        containerEl.empty();
        new Setting(containerEl).setName("Crocuta 地址")
            .addText(text => text.setValue(plugin.settings.server).onChange(async value => {
                plugin.settings.server = value.trim();
                await plugin.saveData(plugin.settings);
            }));
        new Setting(containerEl).setName("应用凭证").setDesc("选择 Crocuta 的同步应用凭证。")
            .addComponent(el => new SecretComponent(this.app, el)
                .setValue(plugin.settings.secret).onChange(async value => {
                    plugin.settings.secret = value ?? "";
                    await plugin.saveData(plugin.settings);
                }));
        new Setting(containerEl).setName("自动同步").setDesc("Obsidian 打开时每分钟检查一次。")
            .addToggle(toggle => toggle.setValue(plugin.settings.auto).onChange(async value => {
                plugin.settings.auto = value;
                await plugin.saveData(plugin.settings);
            }));
    }
}

class ConflictPicker extends FuzzySuggestModal {
    constructor(plugin, direction, paths) {
        super(plugin.app);
        this.plugin = plugin;
        this.direction = direction;
        this.paths = paths;
        this.setPlaceholder(direction === "push" ? "选择要上传本地版本的文件" : "选择要拉取 Crocuta 版本的文件");
    }
    getItems() { return this.paths; }
    getItemText(path) { return path; }
    onChooseItem(path) { void this.plugin.resolveConflict(path, this.direction); }
}

module.exports = class CrocutaSync extends Plugin {
    async onload() {
        this.settings = { ...DEFAULTS, ...await this.loadData() };
        this.conflicts = new Map();
        this.running = false;
        this.building = false;
        this.addSettingTab(new SyncSettings(this));
        this.addCommand({ id: "sync", name: "同步博客文件", callback: () => void this.sync(false) });
        this.addCommand({ id: "build-blog", name: "构建并部署博客", callback: () => void this.buildBlog() });
        this.addCommand({ id: "resolve-local", name: "解决冲突：上传本地版本", callback: () => this.pick("push") });
        this.addCommand({ id: "resolve-remote", name: "解决冲突：拉取 Crocuta 版本", callback: () => this.pick("pull") });
        this.app.workspace.onLayoutReady(() => {
            void this.updateLocalFormat().catch(error => new Notice("Crocuta 图片格式升级失败 · " + error.message, 8000));
        });
        this.registerInterval(window.setInterval(() => {
            if (this.settings.auto && this.settings.secret) void this.sync(true);
        }, 60000));
    }

    onunload() {
        this.building = false;
    }

    updateLocalFormat() {
        if (!this.formatting) {
            this.formatting = this.formatLocalFiles().finally(() => { this.formatting = null; });
        }
        return this.formatting;
    }

    async formatLocalFiles() {
        const vault = this.app.vault;
        const notes = vault.getMarkdownFiles().filter(file => ARTICLE.test(file.path));
        const snapshots = [];
        const migrating = this.settings.imageLinksVersion !== 2;
        const previousFormat = this.settings.imageLinksVersion === 1 ? markdownBeforeReferenceCleanup : legacyMarkdownForServer;
        for (const file of notes) {
            const current = await vault.read(file);
            const embedded = markdownForVault(current);
            const baseline = this.settings.baseline[file.path];
            if (migrating && baseline?.local === await hash(encoder.encode(previousFormat(current)))) {
                baseline.local = await hash(encoder.encode(markdownForServer(current)));
            }
            if (current !== embedded) snapshots.push({ file, current, embedded });
        }
        if (migrating) {
            this.settings.imageLinksVersion = 2;
            await this.saveData(this.settings);
        }
        for (const { file, current, embedded } of snapshots) {
            await vault.process(file, text => text === current ? embedded : markdownForVault(text));
        }
    }

    client() {
        const secret = this.settings.secret && this.app.secretStorage.getSecret(this.settings.secret);
        if (!secret) throw new Error("请先在插件设置中选择应用凭证");
        return new CrocutaClient(endpoint(this.settings.server), secret);
    }

    syncClient() {
        const client = this.client();
        const server = client.origin;
        if (this.settings.baselineServer !== server) {
            this.settings.baseline = {};
            this.settings.baselineServer = server;
            this.conflicts.clear();
        }
        return client;
    }

    async buildBlog() {
        if (this.building) {
            new Notice("Crocuta · 已在跟踪博客任务");
            return;
        }
        if (this.running) {
            new Notice("Crocuta · 请等博客同步或冲突处理完成后再触发");
            return;
        }
        this.building = true;
        let id;
        try {
            const client = this.client();
            id = await client.startBlogBuild();
            if (!this.building) return;
            new Notice("Crocuta · 博客任务已排队", 8000);
            const deadline = Date.now() + 15 * 60 * 1000;
            while (this.building && Date.now() < deadline) {
                await new Promise(resolve => window.setTimeout(resolve, 5000));
                if (!this.building) return;
                const run = await client.getTaskRun(id);
                if (!this.building) return;
                if (run?.status === "succeeded") {
                    new Notice("Crocuta · 博客任务已完成", 8000);
                    return;
                }
                if (run?.status === "failed") {
                    new Notice("Crocuta · 博客任务失败 · " + (run.error || id), 10000);
                    return;
                }
                if (run?.status !== "queued" && run?.status !== "running") {
                    throw new Error("Crocuta 返回了无法识别的任务状态");
                }
            }
            if (this.building) new Notice("Crocuta · 已停止查询，任务仍可在服务端运行 · " + id, 10000);
        } catch (error) {
            if (!this.building) return;
            if (!id && error.status === 409 && error.message === "This task already has an active run.") {
                new Notice("Crocuta · 博客任务已经在排队或运行", 8000);
                return;
            }
            const detail = error.status === 403
                ? "应用凭证缺少 " + (id ? "查询任务" : "触发任务") + "权限"
                : error.message;
            new Notice("Crocuta · " + (id ? "查询博客任务失败 · " + id : "触发博客任务失败") + " · " + detail, 10000);
        } finally {
            this.building = false;
        }
    }

    async local(path) {
        const vault = this.app.vault;
        const file = vault.getFileByPath(path);
        if (!file) return null;
        const text = ARTICLE.test(path) ? await vault.read(file) : null;
        const data = text === null ? await vault.readBinary(file) : encoder.encode(markdownForServer(text)).buffer;
        return { file, text, data, revision: await hash(data) };
    }

    async ensureParents(path) {
        const vault = this.app.vault;
        const segments = path.split("/").slice(0, -1);
        let folder = "";
        for (const segment of segments) {
            folder = folder ? folder + "/" + segment : segment;
            if (!vault.getAbstractFileByPath(folder)) await vault.createFolder(folder);
        }
    }

    async pull(client, path, local, remote, backup = false) {
        const data = await client.download(path, remote);
        const vault = this.app.vault;
        if (backup && local) {
            const destination = "_crocuta-conflicts/" + crypto.randomUUID() + "/" + path;
            await this.ensureParents(destination);
            if (local.text === null) await vault.createBinary(destination, local.data);
            else await vault.create(destination, local.text);
        }
        if (ARTICLE.test(path)) {
            const text = markdownForVault(decoder.decode(data));
            if (local) {
                await vault.process(local.file, current => {
                    if (current !== local.text) throw new Conflict("下载时本地笔记已变化");
                    return text;
                });
            } else {
                await vault.create(path, text);
            }
            return await hash(encoder.encode(markdownForServer(text)));
        }
        if (local) {
            if ((await this.local(path))?.revision !== local.revision) throw new Conflict("下载时本地图片已变化");
            await vault.modifyBinary(local.file, data);
        } else {
            await this.ensureParents(path);
            await vault.createBinary(path, data);
        }
        return remote;
    }

    async sync(quiet) {
        if (this.running) return;
        this.running = true;
        try {
            const client = this.syncClient();
            await this.updateLocalFormat();
            const remote = await client.list();
            const baseline = this.settings.baseline;
            const paths = new Set([...remote.keys(), ...Object.keys(baseline),
                ...this.app.vault.getFiles().map(file => file.path).filter(isManaged)]);
            const ordered = Array.from(paths).sort((left, right) => Number(ARTICLE.test(left)) - Number(ARTICLE.test(right)));
            const failures = [];
            this.conflicts.clear();
            let changed = 0;
            for (const path of ordered) {
                const remoteVersion = remote.get(path);
                let local;
                try {
                    local = await this.local(path);
                    const action = plan(local?.revision, remoteVersion, baseline[path]);
                    if (action === "conflict") throw new Conflict("本地和 Crocuta 的版本需要手动选择");
                    if (action === "forget") delete baseline[path];
                    if (action === "match") baseline[path] = { local: local.revision, remote: remoteVersion };
                    if (action === "pull") {
                        const version = await this.pull(client, path, local, remoteVersion);
                        baseline[path] = { local: version, remote: remoteVersion };
                        changed++;
                    }
                    if (action === "push") {
                        const version = await client.upload(path, local.data, remoteVersion);
                        baseline[path] = { local: local.revision, remote: version };
                        changed++;
                    }
                } catch (error) {
                    if (error instanceof Conflict) this.conflicts.set(path, { local: local?.revision, remote: remoteVersion });
                    else failures.push(path + " · " + error.message);
                }
            }
            await this.saveData(this.settings);
            if (!quiet || changed || this.conflicts.size || failures.length) {
                const first = failures.length ? "\n" + failures.slice(0, 3).join("\n") : "";
                new Notice("Crocuta · 已同步 " + changed + " 个文件，" + this.conflicts.size + " 个冲突，" +
                    failures.length + " 个失败" + first, 8000);
            }
        } catch (error) {
            if (!quiet) new Notice("Crocuta 同步失败 · " + error.message, 8000);
        } finally {
            this.running = false;
        }
    }

    pick(direction) {
        const side = direction === "push" ? "local" : "remote";
        const paths = Array.from(this.conflicts).filter(([, entry]) => entry[side]).map(([path]) => path);
        if (paths.length) new ConflictPicker(this, direction, paths).open();
        else new Notice("没有可处理的冲突，请先同步");
    }

    async resolveConflict(path, direction) {
        if (this.running) return;
        this.running = true;
        try {
            const client = this.syncClient();
            const current = this.conflicts.get(path);
            const local = await this.local(path);
            const remote = (await client.list()).get(path);
            if (!current || current.remote !== remote || current.local !== local?.revision) {
                throw new Conflict("请先重新同步，确认最新版本");
            }
            if (direction === "push" && local) {
                const version = await client.upload(path, local.data, remote);
                this.settings.baseline[path] = { local: local.revision, remote: version };
            } else if (direction === "pull" && remote) {
                const version = await this.pull(client, path, local, remote, true);
                this.settings.baseline[path] = { local: version, remote };
            }
            this.conflicts.delete(path);
            await this.saveData(this.settings);
            new Notice("已解决冲突 · " + path);
        } catch (error) {
            new Notice("Crocuta · " + error.message, 8000);
        } finally {
            this.running = false;
        }
    }
};
