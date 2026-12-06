const { fromMarkdown } = require("mdast-util-from-markdown");

const IMAGE_PATH = "statics/blog/[0-9]{4}/[0-9]{2}/[A-Za-z0-9_-][A-Za-z0-9_.-]*\\.(?:png|jpe?g|gif|webp|avif)";
const IMAGE = new RegExp("^" + IMAGE_PATH + "$");
const SIZE = /^\d+(?:x\d+)?$/i;
const META = new RegExp("^<!-- crocuta-image:([^ ]+) -->");
const FRONT_MATTER = /^(?:\uFEFF)?---[ \t]*\r?\n[\s\S]*?^---[ \t]*(?:\r?\n|$)/m;

function blogImagePath(url) {
    const path = url.replace(/^(?:\/|\.\/)/, "");
    return IMAGE.test(path) ? path : null;
}

function inlineImage(url, alt, title) {
    const label = alt.replace(/[\\[\]*_\x60]/g, "\\$&").replace(/&/g, "&amp;");
    const destination = /[\s()]/.test(url) ? "<" + url.replace(/[<>]/g, encodeURIComponent) + ">" : url;
    const tooltip = title == null ? "" : ' "' + title.replace(/[\\"]/g, "\\$&") + '"';
    return "![" + label + "](" + destination + tooltip + ")";
}

function vaultEmbed(path, alt, title) {
    const alias = alt && !SIZE.test(alt) && !/[\x60|[\]\r\n]/.test(alt) ? alt : "";
    const metadata = title == null ? {} : { title };
    if (alt && !alias) metadata.alt = alt;
    const hint = Object.keys(metadata).length ? "<!-- crocuta-image:" + encodeURIComponent(JSON.stringify(metadata)) + " -->" : "";
    return "![[" + path + (alias ? "|" + alias : "") + "]]" + hint;
}

function collectNodes(node, into) {
    into.push(node);
    for (const child of node.children ?? []) collectNodes(child, into);
}

function replaceRanges(text, edits) {
    for (const { start, end, value } of edits.sort((a, b) => b.start - a.start)) {
        text = text.slice(0, start) + value + text.slice(end);
    }
    return text;
}

function normalizeImageDestination(text, forVault) {
    const pathToken = new RegExp("(^|[\\s(\"'<])(?:/|\\./)?(" + IMAGE_PATH + ")(?=$|[\\s)\"'>])");
    return text.replace(pathToken, forVault ? "$1$2" : "$1/$2");
}

function removeDefinition(body, node) {
    const { start, end } = node.position;
    const lineStart = body.lastIndexOf("\n", start.offset - 1) + 1;
    const newline = body.indexOf("\n", end.offset);
    const lineEnd = newline === -1 ? body.length : newline + 1;
    if (!body.slice(lineStart, start.offset).trim() && !body.slice(end.offset, lineEnd).trim()) {
        return { start: lineStart, end: lineEnd, value: "" };
    }
    return null;
}

function convertMarkdown(text, forVault, cleanReferences = true) {
    const header = FRONT_MATTER.exec(text);
    const front = header?.index === 0 ? header[0] : "";
    const body = text.slice(front.length);
    const nodes = [];
    collectNodes(fromMarkdown(body), nodes);
    const definitions = new Map();
    for (const node of nodes) {
        if (node.type === "definition" && !definitions.has(node.identifier)) definitions.set(node.identifier, node);
    }

    const edits = [];
    const destinationEdits = [];
    const protectedRanges = [];
    const imagePaths = new Set();
    const retainedReferences = new Set();
    for (const node of nodes) {
        const { start, end } = node.position ?? {};
        if (!start || !end) continue;
        if (["code", "inlineCode", "html", "definition", "image", "imageReference"].includes(node.type)) {
            protectedRanges.push([start.offset, end.offset]);
        }
        if (node.type === "definition" && blogImagePath(node.url)) {
            const original = body.slice(start.offset, end.offset);
            const colon = original.indexOf("]:");
            if (colon !== -1) {
                const destinationStart = start.offset + colon + 2;
                destinationEdits.push({ node, start: destinationStart, end: end.offset,
                    value: normalizeImageDestination(body.slice(destinationStart, end.offset), forVault) });
            }
        }
        if (node.type === "linkReference") retainedReferences.add(node.identifier);
        if (node.type !== "image" && node.type !== "imageReference") continue;
        const source = node.type === "image" ? node : definitions.get(node.identifier);
        if (!source) continue;
        const path = blogImagePath(source.url);
        if (path) {
            imagePaths.add(path);
            const value = forVault ? vaultEmbed(path, node.alt ?? "", source.title)
                : inlineImage("/" + path, node.alt ?? "", source.title);
            edits.push({ start: start.offset, end: end.offset, value });
        } else if (node.type === "imageReference" && /^https?:\/\//i.test(source.url)) {
            edits.push({ start: start.offset, end: end.offset, value: inlineImage(source.url, node.alt ?? "", source.title) });
        } else if (node.type === "imageReference") {
            retainedReferences.add(node.identifier);
        }
    }

    const wiki = new RegExp("(?<!\\\\)!\\[\\[(?:/|\\./)?(" + IMAGE_PATH + ")(?:\\|([^\\]\\r\\n]*))?\\]\\]", "g");
    for (const match of body.matchAll(wiki)) {
        const [embed, path, alias = ""] = match;
        const start = match.index;
        if (protectedRanges.some(([first, last]) => start >= first && start < last)) continue;
        imagePaths.add(path);
        if (forVault) continue;
        let end = start + embed.length;
        let metadata = {};
        const hint = META.exec(body.slice(end));
        if (hint) {
            try {
                const decoded = JSON.parse(decodeURIComponent(hint[1]));
                if (decoded && typeof decoded === "object") {
                    metadata = decoded;
                    end += hint[0].length;
                }
            } catch {
                // Leave an unrecognized comment in the Markdown.
            }
        }
        const label = alias.replace(/\|\d+(?:x\d+)?$/i, "");
        const alt = label && !SIZE.test(label) ? label : typeof metadata.alt === "string" ? metadata.alt : "";
        const title = typeof metadata.title === "string" ? metadata.title : null;
        edits.push({ start, end, value: inlineImage("/" + path, alt, title) });
    }
    for (const edit of destinationEdits) {
        const { node } = edit;
        const remove = cleanReferences && imagePaths.has(blogImagePath(node.url)) && !retainedReferences.has(node.identifier)
            ? removeDefinition(body, node) : null;
        edits.push(remove ?? edit);
    }

    const cover = front.replace(/^cover:[ \t]*[^\r\n]*/m, line => normalizeImageDestination(line, forVault));
    return cover + replaceRanges(body, edits);
}

// Revision comparison for notes first synchronized by v0.1.0.
function legacyMarkdownForServer(text) {
    const wiki = new RegExp("!\\[\\[/?(" + IMAGE_PATH + ")(?:\\|([^\\]\\r\\n]*))?\\]\\]", "g");
    const relative = new RegExp("(^|[\\s(\"'<])(?:\\./)?(" + IMAGE_PATH + ")(?=$|[\\s)\"'>])", "g");
    return text.replace(wiki, (_, path, label = "") => "![" + label.replace(/[\[\]]/g, "\\$&") + "](/" + path + ")")
        .replace(relative, "$1/$2");
}

module.exports = {
    IMAGE,
    legacyMarkdownForServer,
    markdownBeforeReferenceCleanup: text => convertMarkdown(text, false, false),
    markdownForServer: text => convertMarkdown(text, false),
    markdownForVault: text => convertMarkdown(text, true),
};
