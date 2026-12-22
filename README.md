<p align="center">
  <img src="branding/logo.png" width="150" alt="anan助教 logo">
</p>

<h1 align="center">anan助教</h1>

<p align="center">
  <strong>课堂互动数字人 · 把这一课要用的文件拖给它就能问</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/平台-Windows%2010%2F11-428283" alt="平台 Windows 10/11">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/绿色便携-U盘可携带-2ea44f" alt="绿色便携">
</p>

---

## 这是什么

**anan助教** 是一个跑在 Windows 桌面上的课堂互动数字人助手：

- 老师把这一课要用的课件、教案、参考资料**一股脑拖给它**，它就基于这些文件回答问题；
- 能**语音提问、语音回答**，数字人有表情、口型和肢体动作；
- 用 PowerPoint / WPS 全屏放映 PPT 时，它会**自动对齐当前放映页**作答；
- 整个软件在一个文件夹里，**拷进 U 盘带走**就能在另一台电脑继续用。

它本质上是一个形象化的文件问答助手：不要求老师判断哪份是课件、哪份是教案，拖进来就行。

## 功能亮点

| 能力 | 说明 |
|---|---|
| 多种文件直接读 | 支持 `.pptx` / `.pdf` / `.docx` / `.md` / `.html`，可以拖文件或整个文件夹 |
| 自动跟页 | 放映 PPT 时自动读取当前页码，按这一页回答 |
| 语音互动 | 按住快捷键说话，松开即答；带语气、表情、口型与动作 |
| 大资料也不怕 | 大部头自动先建「每章一句话」地图，问到哪一章再取哪一章原文 |
| 串讲模式 | 按文档顺序连续讲解，支持「接着讲」 |
| 一键更新 | 右键小人 →「检查更新…」，自动下载、校验、替换并重启，不动你的数据 |
| 绿色便携 | Key、设置、课件缓存都放在程序旁的 `data\` 目录，随文件夹迁移 |
| 可定制形象 | 支持按标准制作并导入自己的数字人形象 |

## 下载与使用

1. 打开本仓库的 [Releases](https://github.com/jloft198479-cyber/anan-assistant/releases)，下载最新版的 Windows 安装包（zip）。
2. 解压到任意文件夹（建议**不要在只读目录**，例如 U 盘可以正常用），双击 **`anan助教.exe`**（或 `启动桌宠.cmd`）。
3. 第一次启动会弹出设置窗：在「连接」页选择平台并填入你自己的 API Key，保存即可。
4. 把这一课的文件直接拖到小人身上，看到脚下出现「已备好」就可以提问了：
   - **按住快捷键**（默认右 Ctrl，可在设置里改）说话，松开即答；
   - 也可以点一下脚下的横条，打字提问；
   - 右键小人可以打开设置、查看关于、**检查更新**或退出。

> 数据都在程序旁的 `data\` 文件夹里；更新程序时只替换程序文件，不会动 `data\`。

## 从源码运行

环境要求：Windows 10/11、Python 3.12、[uv](https://docs.astral.sh/uv/)。

```powershell
uv sync
.venv\Scripts\python.exe -m pytest -q
```

开发模式运行：双击仓库根目录的 `启动桌宠.cmd`（它会用 `.venv` 拉起桌宠并设置 `PYTHONPATH=src`）。

## 打包发布

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

- 成品在 `dist\anan助教\`；
- 同一脚本会生成自动更新所需的 `dist\release\anan-assistant-<版本>-win64.zip` 与 `latest.json`（zip 不含 `data\` 用户数据）；
- 推送版本提交并更新公开分支后，在 GitHub Actions 手动运行 `build-windows` 并选 `publish=true`，工作流会测试、构建并创建 `v<版本号>` Release；也可以把 zip 和 `latest.json` 手动上传到对应标签，让旧版客户端收到更新。

## 项目结构

```text
src/digital_human/   核心源码（桌宠窗口、备课、检索、语音、模型接入、自动更新）
tests/               单元测试（离线，不花真实模型额度）
packaging/           PyInstaller 打包、出厂清理、发布包生成
branding/            品牌 logo、图标、GitHub 社交预览图
web/                 内置数字人形象素材（旧版网页界面已下线）
fixtures/            示例课件
docs/                产品与开发文档
```

更多文档：

- [开发手册](docs/开发手册.md)
- [当前口径索引](docs/当前口径索引.md)
- [数字人形象素材标准](docs/数字人形象素材标准.md)

## 说明

- 软件本身不携带任何 API Key，也不上传播客数据；模型服务由你在设置里自行配置。
- 使用中遇到问题，欢迎在 [Issues](https://github.com/jloft198479-cyber/anan-assistant/issues) 反馈。
