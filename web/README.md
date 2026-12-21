# web/ 目录

旧版「课堂网页窗」（`index.html` / `app.js` / `style.css` / `setup.html`）已于
2026-12-21 清理下线：主程序只保留桌宠模式（`--pet`），旧 `pywebview` 依赖和
`app.py` / `pdf.py` 一并移除。

现在这里只剩：

- `assets/characters/`：桌宠内置形象包（`avatar.json + frames/*.webp`），
  被 `avatar/library.py` 和打包 spec 引用，**不要删**。
