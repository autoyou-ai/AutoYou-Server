<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · **繁體中文** · [日本語](README_ja.md) · [한국어](README_ko.md) · [हिन्दी](README_hi.md) · [Español](README_es.md) · [Français](README_fr.md) · [Deutsch](README_de.md) · [Português (Brasil)](README_pt-BR.md) · [Русский](README_ru.md) · [العربية](README_ar.md)

<img src="../images/logo.png" alt="AutoYou 標誌" width="96" />

# AutoYou Server

### 在你已經擁有的電腦上，執行屬於你自己的 AI 伺服器。

**你不是產品，你是主人。**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[官網](https://www.autoyou.me/) · [應用程式下載](https://www.autoyou.me/downloads/) · [生態系](https://www.autoyou.me/ecosystem/) · [社群](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> 這是簡短的中文介紹。完整且最新的說明以[英文 README](../../README.md)為準；兩者不一致時，請以英文版為準。

> [!IMPORTANT]
> 請只從 [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) 或 [autoyou.me](https://www.autoyou.me/) 取得 AutoYou Server，並透過下方商店連結取得應用程式。名稱相似的儲存庫或複製的 README 並不代表官方下載。

## AutoYou 能做什麼

AutoYou Server 將 AI 模型與你 Windows、macOS 或 Linux 電腦上的智慧代理、檔案、記憶和網頁應用程式連接起來。手機透過加密的 WebRTC 連線成為它的介面。手機使用期間，電腦需要保持喚醒並可被連線。

模型與連線方式分開選擇。Ollama 在你自己的電腦上執行模型；雲端供應商會依其條款接收你傳送的內容，並可能收費。Local Pair 不需要 AutoYou 帳戶。選用的付費 Cloud Pair 協助裝置跨網路找到彼此。

## 選擇你的路徑

| 我想要…… | 從這裡開始 |
| --- | --- |
| 只在手機上私密聊天，不用電腦 | 安裝 [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) 或 [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) 應用程式，用支援的裝置端模型開啟 **Local** 聊天。 |
| 在 Windows 電腦或 Mac 上執行 AutoYou | 從 [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) 或[下載頁](https://www.autoyou.me/downloads/)（Mac）安裝內含伺服器的 AutoYou Full。 |
| 從原始碼、在 Linux 或 Docker 中自行架設 | 依照下方的快速開始操作。 |
| 在程式開發代理中使用 AutoYou 工具 | 請參閱英文 README 的 [MCP 章節](../../README.md#use-autoyou-from-your-coding-agent)。 |

<a id="quick-start"></a>

## 快速開始（原始碼）

目標：先在電腦上得到一次回答，再在手機上得到同樣的回答。需要 Git 與 Python 3.11 或更新版本（建議 3.13）。

1. 安裝 [Ollama](https://ollama.com/download) 以使用本機模型，或準備好雲端供應商的金鑰。
2. 複製並執行啟動器（Windows 上執行 `.\run_autoyou.bat`）：

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. 開啟 http://127.0.0.1:8001/ ，設定伺服器密碼，然後在 **AI & Models** 選擇 **Ollama + Agents** 與一個模型，等待其就緒。
4. 在 **Chat & History** 傳送一則短訊息。若沒有回覆，請先修好模型再配對。
5. 在 **Connectivity** 的 **Local access & unlock** 中點選 **Turn on the home network with HTTPS after restart** 並重新啟動，然後在防火牆放行 8001 連接埠。下方的 **Local Pair** 面板會顯示本機位址與連接埠。
6. 安裝手機應用程式。在主控台開啟 **Security > Automatic Configuration Setup**，用應用程式的 **Settings** 掃描 **Set up your phone** QR 碼，點選 **Connect**，再到 **Chat** 傳送訊息。

設定檔（profile）、命令列參數與疑難排解請見英文版[快速開始](../../README.md#quick-start)。

## 功能一覽

- 與自己的 AI 聊天，AutoYou 不限制訊息數量。
- 即時語音通話：本機語音辨識，支援 30 多種語言的語音回覆。
- Assistant 模式：在手機、電腦或瀏覽器上用喚醒詞呼叫。
- 遠端桌面：從手機檢視並控制你的電腦。
- 遊戲模式與 Game Studio：把電腦上的遊戲串流到手機，或製作離線遊戲。
- 網頁應用工廠與 App Builder：讓智慧代理建置網頁應用程式，或匯入程式碼儲存庫。
- 將電腦上任何本機連接埠分享給已配對的裝置。
- 48 個內建智慧代理，涵蓋筆記、檔案、程式開發、媒體、瀏覽、訓練等。
- 透過 MCP 在 Claude、Codex、Cursor 等開發工具中使用 AutoYou。
- 可連接你自己掌控的 Telegram、Signal 與 WhatsApp。

## 配對與安全

可透過 Local Pair、Bluetooth Pair、Live Pair、一次性代碼、經 Telegram、Signal 或 WhatsApp 的 Auto Pair，或選用的 Cloud Pair 進行配對。新安裝預設為 Secure 模式：配對訊息以伺服器密碼衍生的金鑰加密。Secure Professional 另需驗證器代碼；Secure Professional Maximus 也會加密 AutoYou 管理的本機資料。桌面控制、錄製與檔案存取等強大功能在你開啟前維持關閉。

## 了解更多（英文）

- [運作方式](../../README.md#how-autoyou-works)
- [智慧代理](../../README.md#agents)
- [配對方式](../../README.md#pairing-modes)
- [安全](../../README.md#security-modes-and-tiers)
- [支援的用戶端](../../README.md#supported-clients)
- [常見問題](../../README.md#faq)
- [文件](../../README.md#documentation)
- [參與貢獻](../../README.md#contributing)

## 授權

AutoYou Server 以 [伺服器授權](../../LICENSE) 提供原始碼，並非 OSI 認可的開放原始碼授權。個人與教育用途可在其條件下使用；機構使用或商業利用需另行簽訂 [Enterprise 協議](https://www.autoyou.me/enterprise/)。以 LICENSE 原文為準。

Copyright &copy; 2026 OpenStorey LLC and contributors.
