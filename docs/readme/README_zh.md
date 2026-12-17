<div align="center">

[English](../../README.md) · **简体中文** · [繁體中文](README_zh-TW.md) · [日本語](README_ja.md) · [한국어](README_ko.md) · [हिन्दी](README_hi.md) · [Español](README_es.md) · [Français](README_fr.md) · [Deutsch](README_de.md) · [Português (Brasil)](README_pt-BR.md) · [Русский](README_ru.md) · [العربية](README_ar.md)

<img src="../images/logo.png" alt="AutoYou 标志" width="96" />

# AutoYou Server

### 在你已经拥有的电脑上，运行属于你自己的 AI 服务器。

**你不是产品，你是主人。**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[官网](https://www.autoyou.me/) · [应用下载](https://www.autoyou.me/downloads/) · [生态](https://www.autoyou.me/ecosystem/) · [社区](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> 这是简短的中文介绍。完整且最新的说明以[英文 README](../../README.md)为准；两者不一致时，请以英文版为准。

> [!IMPORTANT]
> 请只从 [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) 或 [autoyou.me](https://www.autoyou.me/) 获取 AutoYou Server，并通过下方商店链接获取应用。名称相似的仓库或复制的 README 并不代表官方下载。

## AutoYou 能做什么

AutoYou Server 把 AI 模型与你 Windows、macOS 或 Linux 电脑上的智能体、文件、记忆和网页应用连接起来。手机通过加密的 WebRTC 连接成为它的界面。手机使用期间，电脑需要保持唤醒并可被访问。

模型与连接方式分开选择。Ollama 在你自己的电脑上运行模型；云端提供商会按其条款接收你发送的内容，并可能收费。Local Pair 无需 AutoYou 账户。可选的付费 Cloud Pair 帮助设备跨网络找到彼此。

## 选择你的路径

| 我想要…… | 从这里开始 |
| --- | --- |
| 只在手机上私密聊天，不用电脑 | 安装 [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) 或 [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) 应用，用受支持的端侧模型打开 **Local** 聊天。 |
| 在 Windows 电脑或 Mac 上运行 AutoYou | 从 [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) 或[下载页](https://www.autoyou.me/downloads/)（Mac）安装包含服务器的 AutoYou Full。 |
| 从源码、在 Linux 或 Docker 中自行部署 | 按下方的快速开始操作。 |
| 在编程智能体中使用 AutoYou 工具 | 参阅英文 README 的 [MCP 部分](../../README.md#use-autoyou-from-your-coding-agent)。 |

<a id="quick-start"></a>

## 快速开始（源码）

目标：先在电脑上得到一次回答，再在手机上得到同样的回答。需要 Git 和 Python 3.11 或更新版本（推荐 3.13）。

1. 安装 [Ollama](https://ollama.com/download) 以使用本地模型，或准备好云端提供商的密钥。
2. 克隆并运行启动器（Windows 上运行 `.\run_autoyou.bat`）：

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. 打开 http://127.0.0.1:8001/ ，设置服务器密码，然后在 **AI & Models** 中选择 **Ollama + Agents** 和一个模型，等待其就绪。
4. 在 **Chat & History** 中发送一条短消息。如果没有回复，请先修好模型再配对。
5. 在 **Connectivity** 的 **Local access & unlock** 中点击 **Turn on the home network with HTTPS after restart** 并重启，然后在防火墙中放行 8001 端口。下方的 **Local Pair** 面板会显示本机地址和端口。
6. 安装手机应用。在控制台打开 **Security > Automatic Configuration Setup**，用应用的 **Settings** 扫描 **Set up your phone** 二维码，点按 **Connect**，然后在 **Chat** 中发送消息。

配置档（profile）、命令行参数和故障排除见英文版[快速开始](../../README.md#quick-start)。

## 功能一览

- 与自己的 AI 聊天，AutoYou 不限制消息数量。
- 实时语音通话：本地语音识别，支持 30 多种语言的语音回复。
- Assistant 模式：在手机、电脑或浏览器上用唤醒词呼叫。
- 远程桌面：从手机查看并控制你的电脑。
- 游戏模式与 Game Studio：把电脑上的游戏串流到手机，或制作离线游戏。
- 网页应用工厂与 App Builder：让智能体构建网页应用，或导入代码仓库。
- 把电脑上任意本地端口共享给已配对的设备。
- 48 个内置智能体，涵盖笔记、文件、编程、媒体、浏览、训练等。
- 通过 MCP 在 Claude、Codex、Cursor 等编程工具中使用 AutoYou。
- 可连接你自己控制的 Telegram、Signal 和 WhatsApp。

## 配对与安全

可通过 Local Pair、Bluetooth Pair、Live Pair、一次性代码、经 Telegram、Signal 或 WhatsApp 的 Auto Pair，或可选的 Cloud Pair 进行配对。新安装默认为 Secure 模式：配对消息使用由服务器密码派生的密钥加密。Secure Professional 额外需要验证器代码；Secure Professional Maximus 还会加密 AutoYou 管理的本地数据。桌面控制、录制和文件访问等强大功能在你开启前保持关闭。

## 了解更多（英文）

- [工作原理](../../README.md#how-autoyou-works)
- [智能体](../../README.md#agents)
- [配对方式](../../README.md#pairing-modes)
- [安全](../../README.md#security-modes-and-tiers)
- [支持的客户端](../../README.md#supported-clients)
- [常见问题](../../README.md#faq)
- [文档](../../README.md#documentation)
- [参与贡献](../../README.md#contributing)

## 许可证

AutoYou Server 以 [服务器许可证](../../LICENSE) 提供源码，并非 OSI 认可的开源许可证。个人和教育用途可在其条件下使用；机构使用或商业利用需另行签订 [Enterprise 协议](https://www.autoyou.me/enterprise/)。以 LICENSE 原文为准。

Copyright &copy; 2026 OpenStorey LLC and contributors.
