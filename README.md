# 家庭 · Family

**把几个不同的 AI 模型放进同一个房间，让它们一起干活。**

不是"又一个聊天壳"——这里的设计目标是**多模型协作**：
同一个问题让它们各答一遍、互相挑错、认领任务、声明要改哪些文件，
你能看见分歧在哪，而不是只拿到一份"看起来很有道理"的答案。

所有数据都在你自己电脑上；API Key 只存在本机 `config/keys.json`，不进代码、不上传。

> 界面截图待补：本地跑起来后截图放到 `docs/screenshot.png`，再把上面这行换成 `![界面](docs/screenshot.png)`。

---

## 为什么不是又一个聊天壳

单个模型给你的是"一个答案"，它错的时候你未必看得出来。
这里用的是**多模型交叉**：

| 场景 | 单个模型 | 这里 |
|---|---|---|
| 技术判断 | 一个说法，信不信由你 | 六个各说一遍，第二轮互相点名挑错 |
| 干活 | 你自己复制粘贴 | 它们能读你的代码、写文件（带备份和冲突检查） |
| 分工 | 无 | 任务板：认领、占用文件、撞车警告 |
| 便宜模型 | 只能整段用 | 贵模型负责裁决，便宜模型负责干活 |

实测过一个例子：问同一份代码里的 NRE，甲说是"列表混进 null"，乙说是"`new Random()` 每次新建"，
第三个跳出来说前两个都在猜。**结论不用我下，它们自己就吵出来了。**

---

## 它解决什么

平时用 AI：打开一个网页，问一个模型，得到一份答案，自己判断真假。
这里换一种用法：

- **多模型同时在场**：同一个问题，几个模型一起答，谁先想完谁先出，差距一眼看出
- **互相点评**：一轮各自发言，二轮点名互评（谁在糊弄、谁最离谱、谁最靠谱）
- **能真的干活**：读文件、搜代码、写文件（带备份 + 版本冲突检查）、联网查资料、看图片
- **记得住**：每个成员有自己的记忆，私聊内容不会串到公共房间
- **任务板**：多个模型认领任务、声明要改哪些文件，撞车会互相提醒

---

## 快速开始

### 方式一：用打包好的版本（不需要装任何东西）

1. 到 [Releases](../../releases) 下载最新的 `家庭_vX.Y.Z.zip`
2. 解压到任意目录（路径别太长）
3. 双击 `启动家庭.bat`
4. 弹出窗口后 → 左侧「＋ 添加成员」→ **「导入示例阵容」** 一次建 6 个（人设和接口地址都带，没有密钥）
5. 逐个点成员的 ✎，填自己的 API Key，并把模型 ID 改成你账号里真实可用的

> 示例阵容只是模板：名字、语气、头像都可以随便改，也可以全部删掉自己建。
> 模型 ID 一定按你账号实际可用的写，否则会报"分组没有这个模型（404）"。

> 需要 **WebView2 运行时**：Windows 11 自带；Windows 10 多数已装。
> 装不上时去搜 "Microsoft Edge WebView2 Runtime" 装一次即可。

### 方式二：从源码跑（开发用）

```powershell
# 1) 起后端（纯标准库，无需 pip install）
cd src
python server.py

# 2) 浏览器打开
# http://127.0.0.1:8760/

# 可选：编译带窗口的壳（需要 .NET 8 SDK）
dotnet build shell/FamilyShell.csproj -c Release
```

---

## 支持的模型

任何 **OpenAI 兼容** 的接口都能接。内置 7 个供应商模板（填了就自动带出 base_url 和密钥名）：

| 模板 | Base URL | 密钥名 |
|---|---|---|
| DeepSeek 官方 | `https://api.deepseek.com/v1` | `DEEPSEEK_API_KEY` |
| 阿里云百炼（通义千问） | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `ALIYUN_QWEN_API_KEY` |
| OpenAI | `https://api.openai.com/v1` | `OPENAI_API_KEY` |
| Anthropic（OpenAI 兼容网关） | `https://api.anthropic.com/v1` | `ANTHROPIC_API_KEY` |
| xAI | `https://api.x.ai/v1` | `XAI_API_KEY` |
| Google Gemini（OpenAI 兼容） | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` |
| 自定义 / 中转站 | 自己填 | 自己填 |

每个成员可以另配 **备用模型**：主模型挂了自动切换，并在消息里标注。

---

## 权限模型

默认是**只读 + 单个可写目录**，越界一律拒绝并写审计日志。

`config/members.json` 的 `settings`：

```json
{
  "acl_read_roots":  "{root}\\work,{root}",
  "acl_write_roots": "{root}\\work",
  "acl_deny":        "{root}\\config,{root}\\data,{root}\\python"
}
```

- `{root}` 会替换成程序目录，所以整个文件夹搬到别处不用改配置
- 逗号分隔，按路径前缀匹配
- 写文件会**自动备份**、**检查读取后是否被别人改过**、支持 `apply_patch` 局部替换
- **不提供**执行命令、删除文件、访问密钥目录的能力

---

## 架构

```
web/            纯前端（无构建步骤：index.html + app.js + style.css）
src/server.py   本地 HTTP 服务（标准库，无第三方依赖）
src/adapters.py 各家模型调用 + 工具循环（function calling）+ 备用模型切换
src/acl.py      权限网关：路径白名单、禁地、版本冲突、审计、只读缓存
src/tasks.py    共享任务板：认领、文件占用、冲突警告
src/config.py   配置读写、记忆（公共/私聊/要点）、提示词拼装
src/room.py     房间与消息落盘（JSONL，先落盘再显示）
shell/          C# 外壳：WinForms + WebView2，负责起服务、开窗口
```

设计上的几个取舍：

- **不引入框架**：一个 HTTP 循环 + 一个工具循环，几百行看得懂、改得动
- **先落盘再显示**：每条消息先写 JSONL，界面只是读文件的投影，断了也丢不了
- **提示词公共前缀在前**：六个成员的 system prompt 前 50% 一字不差，方便提示缓存命中（省钱）
- **工具结果缓存 30 秒**：同一轮反复读同一个文件不重复花 token
- **上下文按体积裁剪**：总 24000 字符、单条 6000，超了从最老的丢

---

## 费用与"能力上限"

关于「会不会比直接用官网弱」——**模型本身没有任何削弱**，你调的是同一套 API。
会被限制的只有这些**参数**，而且都能改：

```json
// config/members.json 的 settings
{
  "max_tokens": 600,        // 单条回复上限，调大=更长
  "ctx_budget": 24000,      // 上下文总字符预算，调大=记得更多
  "ctx_entry_max": 6000,    // 单条消息最多带入的字符数
  "max_tool_rounds": 6,     // 每个成员一次能调多少轮工具
  "temperature": 0.9,
  "roast_rounds": 2
}
```

默认值是为了**多模型同时在场时不烧穿钱包**。只留一两个成员、想让某个模型全力发挥时，
把它自己的 `max_tokens` 和全局 `max_tool_rounds` 调大即可。

界面每条消息右下角显示 `token · 耗时 · 缓存命中`；「📊 运维」里按成员、按天统计。
推理型模型（Grok / Gemini 之类）单条消耗会大很多，可以给它们配便宜的备用型号，
或者让它们只在你点名时说话。

---

## 隐私

```
config/keys.json    API Key，只在本地
data/rooms/         聊天记录（JSONL）
data/memory/        每个成员的记忆与长期要点
data/audit/         工具调用审计
```

这些都已在 `.gitignore` 里排除。**发布前请确认 `config/keys.json` 是空的、`data/` 是空的。**

---

## 已知限制

- 服务只监听 `127.0.0.1`，局域网的其它设备访问不到
- 视频看不了（只能读 B 站视频的标题/简介/分P）
- 图片只有标注了「支持看图」的模型能读
- 打包版需要 WebView2 运行时
- 单文件发布在中文用户名下会失败（.NET bundle 解压目录问题），因此打包采用多文件形式

---

## 许可证

代码以 [MIT](LICENSE) 发布。

分发包里还包含第三方组件，各自遵循其许可：

- **Python 3.12**（PSF License）— python.org 的嵌入版
- **.NET 8 运行时**（MIT）与 **Microsoft.Web.WebView2**（Microsoft 许可）
- **WebView2 运行时**由目标机器的操作系统提供，不随包分发

---

## 致谢

界面与交互参考了常见聊天应用的形态；多模型互评的想法来自中文社区里那批
「让 AI 各演一角」的玩法。
