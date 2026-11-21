# Text Parsing Engine

软总线（remote bus）文本解析引擎：把 EPUB / MOBI / PDF / TXT / MD 解析成统一的
`fnreader.ebook.v1` JSON，供阅读服务端直接渲染；EPUB / MOBI 可由在线安卓客户端代理解析，
客户端不在线时由服务端本地兜底。

本仓库是 [FnReader](https://github.com/TZYLXS/FnReader)（legado-web 服务端）与
[yuedu-pro](https://github.com/TZYLXS/yuedu-pro)（安卓客户端）中电子书解析部分的独立提取。

当前代码已对齐到 **FnReader 3.0.0 基线（`78231d1`，2026-11-22）**；上一次端到端验证是
FnReader 2.0.7 debug 服务端 + yuedu-pro 2.0.6（2026-11-15，NAS `/vol4` + MuMu Android 12L）。
本轮只做代码对齐，未重跑端到端。

## 能力

- 目录扫描：定时扫描配置目录，识别 `.epub` `.mobi` `.prc` `.azw` `.azw3` `.pdf` `.txt` `.md` `.markdown`。
- 任务派发：EPUB / MOBI 优先派给在线客户端，整本下发，客户端分片回传 JSON。
- 兜底：无在线客户端、客户端迟迟不开工、解析中掉线时，服务端本地解析。
- 渲染：服务端只读 JSON 输出目录与正文，不再碰原文件。
- 客户端解析：EPUB（EPUB2 NCX / EPUB3 nav）、MOBI6（PalmDOC 压缩、EXTH 元数据）。
- 目录先行：客户端可只回传 part0（`tocOnly:true`），正文按需由 `ebook-chapter` 任务补齐。
- PDF：文本层解析；中文 CID 字体导致乱码时，若系统装有 Ghostscript 会改用 `txtwrite` 重抽，
  仍失败则返回 `font-encoding`；分页图由 `pdfpages.js` 生成。
- TXT / MD：优先按章节规则智能分章（`txtrule.js` / `markdown.js`），识别不出才整本单章。
- 模式开关：`ebookMode = proxy | local | off`，另有 `treProxy` 控制是否派给 TRE 类代理。
- 不支持：KF8/AZW3（客户端返回 `kf8-unsupported`）、图片二进制（v1 只保留占位）。

## 仓库结构

```
server/ebook/            服务端引擎（Node.js，仅额外依赖 legado-web 已有的 cheerio）
  store.js               登记表 + 书目录 + 章节/分片落盘
  html.js                HTML → 段落块（k/t）
  epub.js                EPUB 解析
  mobi.js                MOBI6 解析
  pdf.js                 PDF 文本层解析（含 Ghostscript 兜底）
  pdfpages.js            PDF 分页图片生成
  text.js                TXT 解析
  local.js               本机解析 + 客户端分片校验入库（含 part0 锁 / toc-only）
  bus.js                 软总线调度、兜底、看门狗、模式开关
  scan.js                目录扫描（含内部目录排除、权限放开、书架联动钩子）
  render.js              ebook://<sha1> 目录/正文渲染
server/markdown.js       Markdown 分章（local.js 依赖）
server/txtrule.js        TXT 智能分章（local.js 依赖）
android/reference/
  FnReaderEbook.kt       安卓端 EPUB/MOBI 解析、分片构造、toc-only 与单章回传（参考实现）
docs/
  AI-INTEGRATION.md      给另一个 AI 的完整接入说明（主文档）
```

## 快速判断要不要用

- 服务端要把本地电子书变成可读的 `ebook://` 书，并且希望把 EPUB/MOBI 解析卸载到手机：用本引擎。
- 只需要纯解析库、不要软总线：可以只取 `epub.js` / `mobi.js` / `pdf.js` / `text.js` / `markdown.js` /
  `txtrule.js` 和 `local.js`。
- 安卓端已经有自己的解析器：可以只接服务端 + 协议，客户端按 `AI-INTEGRATION.md` 的 JSON 契约实现。

## 接入

先读 [`docs/AI-INTEGRATION.md`](docs/AI-INTEGRATION.md)。它按“服务端 → 协议 → 安卓端 → 验收”的顺序写了
文件落点、函数签名、接口、状态机、坑位和验收命令。

## 已验证环境

| 项 | 值 |
| --- | --- |
| 代码基线 | FnReader 3.0.0（`78231d1`）/ yuedu-pro、yuedu-android4 2.6.30.x |
| 端到端验证（历史） | FnReader 2.0.7 debug（端口 1123，NAS `/vol4`）+ yuedu-pro 2.0.6，MuMu Android 12L |
| 结果（历史） | EPUB/MOBI `source=device`；暂停设备后 `source=server`；新书扫描自动派发；`/api/toc`、`/api/content` 返回 `via=ebook-json` |

## 来源

从以下仓库的工作区提取，保留原始模块划分与协议版本：

- FnReader：`legado-web/app/server/src/ebook/*`、`src/markdown.js`、`src/txtrule.js`、`src/server.js`、
  `src/remote.js`、`src/store.js`
- yuedu-pro：`app/src/main/java/io/legado/app/model/FnReaderEbook.kt` 及桥接服务调用点

## 与上游的同步方式

```bash
# 以 FnReader 主线为准，逐文件取上游版本（不要手改，避免再漂移）
git -C <FnReader> show origin/main:legado-web/app/server/src/ebook/bus.js > server/ebook/bus.js
# local.js / pdf.js / scan.js / pdfpages.js 同理
git -C <FnReader> show origin/main:legado-web/app/server/src/markdown.js > server/markdown.js
git -C <FnReader> show origin/main:legado-web/app/server/src/txtrule.js > server/txtrule.js
```

对齐后跑 `node --check` 逐个语法校验；`epub.js` / `mobi.js` / `html.js` 需要 `cheerio` 才能实际加载。
