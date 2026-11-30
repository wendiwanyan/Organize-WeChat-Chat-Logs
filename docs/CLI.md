# 命令行与开发工具

可选 CLI 主要处理文件传输助手的已有导出；它与桌面版的任意已打开会话读取是不同入口。以下命令均从项目根目录执行。优先使用桌面版时，请先阅读[使用说明](<../desktop/README.md>)。

## 1. 无密钥体验

需要 Python 3.10+，运行时无第三方依赖，无需安装。以下命令在项目根目录执行。

```bash
PYTHONPATH=src python3 -m wechat_weekly prepare \
  --input examples/messages.json \
  --output data/demo-week.json \
  --timezone America/Los_Angeles \
  --now 2026-11-29T12:00:00-08:00

PYTHONPATH=src python3 -m wechat_weekly preview \
  --input data/demo-week.json \
  --output reports/demo-request.md
```

预期保留 **4 条**文件传输助手记录，排除 **2 条**范围外记录、**1 条**其他会话记录。预览展示将发给模型的文本及限制说明，但**不联网、不识别图片、不抓取文章**。

正常使用**省略 `--now`**，默认从执行时刻向前滚动 168 小时。示例中的 `--now` 仅用于可重复演示。

- 默认本机时区；建议显式指定实际使用的 IANA 时区。示例使用 America/Los_Angeles，不代表把所有微信记录解释成这个时区。
- 所有窗口均为 **[start,end)**：包含开始，不含结束；未来记录不纳入。
- 导出工具按自然日导出时可略放宽范围，再由本工具精确筛选。
- 自定义范围用 `--start 2026-11-22T00:00:00-08:00 --end 2026-11-29T00:00:00-08:00`。
- 无偏移时间按指定时区解释；遇夏令时歧义/不存在的时间会报错，不静默猜测。
- 输出文件必须不存在，程序不覆盖已有文件。重复演示请换输出文件名。

## 2. 导入已有导出

支持 JSON 和 UTF-8 CSV（含 BOM）；不支持直接读取微信加密 DB，不执行第三方工具。

### 明确会话的 JSON（推荐交换格式）

```json
{
  "conversation": "filehelper",
  "messages": [
    {
      "id": "原导出消息ID（如有）",
      "timestamp": "2026-11-28T18:30:00-08:00",
      "type": "mixed",
      "text": "原导出保留下来的文字",
      "links": ["https://example.com/article"],
      "attachments": [{"path": "images/screenshot.png", "mime_type": "image/png"}]
    }
  ]
}
```

`conversation` 可放在顶层或每条消息中，接受精确的 `filehelper`、`文件传输助手`、`File Transfer Assistant`；已标为其他会话的记录永不因 `--assume-filehelper` 而被纳入。冲突的顶层会话会被拒绝。

正文支持 `text/content/内容`，时间支持 `timestamp/time/时间`，含时区 ISO、Unix 秒/毫秒均可。附件在导入时**只存路径，不打开**。链接仅提取 URL，不抓正文。无 ID 时按内容指纹＋出现序号生成独立 ID，保留同秒同正文的重复出现；只有同一真实源 ID 的相同内容才去重，故最好由导出器保留真实消息 ID。同 ID 内容不一致会报错。非 ASCII 或不适合引用的 ID 会映射成稳定 ID，并在 `source.original_id` 保留原值。

### qwe11223 原生 CSV 适配

支持该项目的八列格式：

```csv
日期,时间,发送者,是否本人,类型,内容,语音转写,媒体文件
```

```bash
PYTHONPATH=src python3 -m wechat_weekly prepare \
  --input exports/filehelper.csv --output data/week.json \
  --timezone America/Los_Angeles --assume-filehelper
```

**只有人工确认文件仅含文件传输助手时才能使用 `--assume-filehelper`**：该 CSV 没有会话标识，程序无法独立证明其来源。不能用“发送者”或文件名猜测会话。

适配器正确处理日期＋时间、引号、逗号、多行内容和媒体路径，并保留原 CSV 字段以供核对。但不能恢复上游已丢失的信息：

- CSV 的文本是上游处理后的显示文本，**不是无损微信原文**；没有真实消息 ID 或时区。
- 链接卡片有标题时可能丢失 URL，不能声称已读取对应文章。
- 当前上游 CLI 的 **v3 图片仅能确认占位导出**；媒体路径也可能为空或已失效。
- v3 的本人/对方方向需要用已知消息核对；本工具不据方向推断你的意图。
- 不读取媒体路径指向的微信缓存、不下载 CDN 图片，也不自动修复媒体。

## 3. 之后配置模型 API

先用 `preview` 检查准备上传的消息。API Key 不放命令行、不提交仓库、不发到聊天，建议通过本机密钥管理器或终端隐藏输入设置环境变量：

```bash
export WECHAT_AI_BASE_URL="https://你的服务地址/v1"
export WECHAT_AI_MODEL="你的模型名"
# 将 WECHAT_AI_API_KEY 安全注入环境；程序只从环境变量读取密钥。

PYTHONPATH=src python3 -m wechat_weekly summarize \
  --input data/week.json --output reports/week.md --allow-upload
```

配置模板见 [.env.example](<../.env.example>)；程序**不会自动加载该文件**。当前支持 OpenAI 兼容的 `chat/completions`，其余厂商原生格式需要另加适配。`BASE_URL` 应带真实的 API 前缀（如 `/v1`），程序追加 `/chat/completions`，也接受完整端点。

- **没有 `--allow-upload` 不发请求**。该授权包括选中消息的文字、URL、时间、文件名/附件路径、来源字段及其他元数据。
- 默认不上传图片像素；链接正文始终不自动抓取。
- 仅允许远程 HTTPS；本地模型可使用 localhost / 127.0.0.1 / ::1 的 HTTP。拒绝所有重定向，不把密钥转交其他地址。
- 未配置密钥、窗口无消息、配置无效均在联网前报错。不自动重试，避免重复收费。
- 当前一周一次请求，**没有分块/长上下文预算或自动压缩**；消息很多时应缩短范围，避免超出模型上下文和预算。
- 提示词要求模型忽略记录中的操作指令，不传工具定义；这是防护措施，不是模型绝不出错的保证。

### 可选：视觉模型识别图片

只有在图片已成功导出、位于你明确允许的目录，且模型支持视觉输入时启用：

```bash
PYTHONPATH=src python3 -m wechat_weekly summarize \
  --input data/week.json --output reports/week-with-images.md \
  --allow-upload --include-images --image-root exports/media
```

附件路径须相对 `--image-root`（如 `images/screenshot.png`），不能是绝对路径、URL、越界路径或符号链接。只读 PNG/JPEG/WebP 普通文件，每张最多 5 MiB、每次最多 10 张；超限/缺失会报错，不静默丢图。不支持微信 `.dat`、HEIC 的自动解码。默认无本地 OCR；启用后将像素交给视觉模型识别，仍需人工核验。

### 报告结构

主题聚合、独特想法与重复主题关联、原文明示待办、AI 建议（分开标注）、资料局限。真实引用转换为报告内的来源链接，并附上导出记录索引；未知 ID 会被标记。索引由程序生成，不由模型改写。**引用存在不证明结论正确**，目前也不会验证每一句结论是否有引用。

报告会转义模型输出和警告中的 HTML，禁用 Markdown 图片自动加载，保留普通可点击链接；保护范围是标准 Markdown，不涵盖任意编辑器插件。建议使用可信预览器，避免点击未知链接。

默认以一周为整理单位；界面抓取可用 `--days` 指定更长范围。不宣称已经实现跨次记忆、全文文章摘要或完整图片理解。

## 4. Mac 实机验证与导出边界

### 已验证：辅助功能界面读取（实验性）

用户手动授予运行本项目的应用辅助功能权限，并将微信切到文件传输助手后，可使用 `scripts/` 下的只读探针与抓取脚本。只读探针默认只看角色和几何结构，不读取会话列表文本；抓取脚本每次核对右侧会话标题，跳过输入框、时间窗口外的正文和未找到时间标签的首条记录，不读取数据库、剪贴板或图片像素，不发送消息。滚动脚本只改变该会话消息区域的滚动位置。

```bash
# 先检查结构。下面的路径仅适配这次核对过的 3.8.8 窗口布局。
python3 scripts/wechat_ui_probe.py --depth 3
# 默认最近10条；--all-loaded 只扩大到已加载且界面时间归入一周的记录。
python3 scripts/wechat_ui_capture.py --output data/ui-sample.json
python3 scripts/wechat_ui_scroll.py --top
python3 scripts/wechat_ui_capture.py --all-loaded --output data/ui-loaded-week.json
python3 scripts/wechat_ui_scroll.py --bottom
```

- **不是稳定的无人值守导出接口**：UI 路径、42px 时间行和英文时间格式依赖当前布局；窗口或语言变更需重新检查。标题核对也不是数据库会话 ID 验证，须由用户先选中文件传输助手。
- 抓取脚本本身不滚动、不保证历史已加载完；须检查已加载列表跨过所选时间范围起点且保留最新记录，才能谈本次界面覆盖范围，不能据此证明数据库无损完整性。若抓取过程中列表子项数量变化，会丢弃该次取样，不输出混合快照。
- 只采集已核对过承载消息正文的 `AXTitle` 属性，不将可能附带无关链接的 `AXDescription/AXValue` 合并为正文；所采集文字原样保留。时间标记明确标为**非精确消息时间**；行 ID 只在当前取样内有效，不是真实微信消息 ID，不能用于跨次去重。目前不会将其冒充精确时间的标准导入包。夏令时回拨时重复的本地分钟无法仅凭界面判定 UTC 偏移。
- 图片可能只有 `Sent aPhoto`，文件只有文件名；引用可能是拼接的显示文字。没有读取正文就不声称已理解内容。当前不自动打开链接或附件。
- 脚本输出使用 0600，拒绝覆盖已有文件，数据仍保存在被 Git 忽略的本地目录。本地抓取与离线转换本身不调用模型；只有明确配置并授权的总结操作才会调用模型 API。

### 月度导出（仍为界面显示文字）

`--days 30` 表示滚动 720 小时（夏令时切换时本地时钟可能相差一小时）。可用 `--now` 固定时间范围终点，必须带偏移；`--timezone` 默认 America/Los_Angeles。先用仅日期模式逐次确认加载进度，覆盖起点后再读取正文：

```bash
# 一次滚动可能触发异步历史加载；观察日期后再决定是否需要下一次。
python3 scripts/wechat_ui_capture.py --days 30 --metadata-only --quiet
# 只有确认窗口起点已被覆盖，且列表稳定后，才导出正文。
python3 scripts/wechat_ui_capture.py --days 30 --all-loaded \
  --output data/ui-month.json --quiet
python3 scripts/export_ui_records.py --input data/ui-month.json \
  --output-dir exports/month-new
```

离线转换器在全新目录生成 JSON、UTF-8 BOM CSV、按日期分组的 Markdown 与统计清单，不调用模型、打开附件或访问网址。JSON 保留取样原值；CSV 对公式前缀作文本化处理，正文列为 JSON 字符串数组；Markdown 正文使用动态代码围栏，元数据另行转义。以上格式均保留重复出现的记录，但无法恢复上游未暴露的消息正文和源 ID。

### 交互式引用整理（离线网页）

[引用报告生成器](<../scripts/build_citation_report.py>)把已整理的观点与现有界面记录连接起来，使用[单文件模板](<../assets/citation_report.html>)生成可用浏览器打开的 HTML：悬停或键盘聚焦引用编号预览原话，点击定位并高亮，再从原文返回刚才的引用。带搜索，支持小屏和深浅色；没有 JavaScript 时仍保留原生标题预览、锚点和返回链接。

```bash
python3 scripts/build_citation_report.py --input data/ui-month.json \
  --outline data/citation-outline.json --output exports/month-new/review.html
```

- 观点提纲需显式给出 `lead`、`sections[].items[].statements[]` 的文字与 `sources` 行号；AI 建议单独标记，不伪装为原文承诺。
- 提纲的 `source_fingerprint` 必须等于生成器同名函数计算的取样摘要；防止把只在一次取样内有效的行号套到另一份记录。
- 所有笔记按文字转义，不执行原话中的 HTML 或指令；视图隐藏带常见凭据参数的 URL，原始导出不改动。这不是全面匿名化，页面仍是私人资料。
- 无外链资源和上传逻辑，内嵌脚本/样式使用 CSP 内容哈希；输出权限 0600，拒绝覆盖已有文件。浏览器交互属于导出的网页，不会改变聊天气泡本身；若内置预览禁止脚本，下载后在浏览器打开。

### 未执行：第三方数据库导出

候选 [qwe11223/wechat-exporter-mac](https://github.com/qwe11223/wechat-exporter-mac) 声称支持 3.x/4.x，MIT。静态检查基于提交 `231884e745d03206629dafbc6e13339269dc96c3`，**未在微信 3.8.8 (28585) 实机验证**。

- 不建议直接双击其启动脚本：无缓存时可能进入重签和提密钥流程。
- `--contact filehelper` 是模糊匹配，不是精确 ID 匹配，不能配 `--yes` 当作可靠的无人值守导出。
- 即使最终只导出一个会话，上游流程也会先解密账号相关数据库，隐私接触面大于文件传输助手。
- 已有合法密钥缓存时，CLI 的 `--key-method cache` 不回退内存扫描；但仍会产生明文副本，不能称为“无风险只读”。
- 本项目不附一键提密钥、sudo、重签或关闭系统保护的命令。进一步接入前，应先确认能接受的导出方式和隐私边界，再核验少量已知消息（时间、会话、内容、图片、URL）。

源码依据：[CSV 字段](https://github.com/qwe11223/wechat-exporter-mac/blob/231884e745d03206629dafbc6e13339269dc96c3/export/csv_exporter.py)、[v3/v4 主流程](https://github.com/qwe11223/wechat-exporter-mac/blob/231884e745d03206629dafbc6e13339269dc96c3/main.py)、[链接解析](https://github.com/qwe11223/wechat-exporter-mac/blob/231884e745d03206629dafbc6e13339269dc96c3/core/message_parser.py)、[密钥调度](https://github.com/qwe11223/wechat-exporter-mac/blob/231884e745d03206629dafbc6e13339269dc96c3/core/key_extractor.py)。

## 5. 隐私、开发与测试

真实导出、明文 JSON、预览和周报都很敏感。默认输出权限为 0600，新目录为 0700；已有父目录、磁盘加密、同步软件和备份的权限由你管理。`.gitignore` 排除常见数据目录和密钥，但**忽略规则不等于加密或泄密防护**。使用模型 API 时，文字/已选图片会交给服务商处理，不能称为全程离线。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m wechat_weekly --help
```

测试全部使用临时文件、虚构内容和 mock API，不读取真实微信数据、不调用真实模型。CLI 是独立的导入与报告模块，不依赖知识库或定时任务。
