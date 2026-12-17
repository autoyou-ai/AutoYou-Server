<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · [繁體中文](README_zh-TW.md) · **日本語** · [한국어](README_ko.md) · [हिन्दी](README_hi.md) · [Español](README_es.md) · [Français](README_fr.md) · [Deutsch](README_de.md) · [Português (Brasil)](README_pt-BR.md) · [Русский](README_ru.md) · [العربية](README_ar.md)

<img src="../images/logo.png" alt="AutoYou ロゴ" width="96" />

# AutoYou Server

### いま持っているコンピューターで、自分だけの AI サーバーを。

**あなたは製品ではありません。所有者です。**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[ウェブサイト](https://www.autoyou.me/) · [アプリ](https://www.autoyou.me/downloads/) · [エコシステム](https://www.autoyou.me/ecosystem/) · [コミュニティ](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> これは日本語による簡単な紹介です。完全で最新の情報は[英語版 README](../../README.md)にあります。内容が異なる場合は英語版に従ってください。

> [!IMPORTANT]
> AutoYou Server は [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) または [autoyou.me](https://www.autoyou.me/) からのみ入手し、アプリは下のストアリンクから入手してください。似た名前のリポジトリやコピーされた README は公式の配布物ではありません。

## AutoYou でできること

AutoYou Server は、AI モデルを Windows・macOS・Linux コンピューター上のエージェント、ファイル、メモリ、Web アプリにつなぎます。スマートフォンは暗号化された WebRTC 接続でそのインターフェースになります。スマートフォンから使う間は、コンピューターをスリープさせず到達可能にしておく必要があります。

モデルと接続方法は別々に選びます。Ollama は自分のコンピューターでモデルを実行します。クラウドプロバイダーは送信内容を自社の規約に基づいて受け取り、料金が発生する場合があります。Local Pair に AutoYou アカウントは不要です。有料オプションの Cloud Pair は、ネットワークをまたいでデバイス同士を見つけるのを助けます。

## 使い方を選ぶ

| やりたいこと | 始め方 |
| --- | --- |
| コンピューターなしでスマートフォンだけで非公開チャット | [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) または [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) アプリを入れ、対応するオンデバイスモデルで **Local** チャットを開きます。 |
| Windows PC または Mac で AutoYou を動かす | サーバーを含む AutoYou Full を [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) または[ダウンロード](https://www.autoyou.me/downloads/)（Mac）から入手します。 |
| ソース、Linux、Docker で自分でホストする | 下のクイックスタートに従います。 |
| コーディングエージェントから AutoYou のツールを使う | 英語版 README の [MCP の節](../../README.md#use-autoyou-from-your-coding-agent)を参照してください。 |

<a id="quick-start"></a>

## クイックスタート（ソース）

目標：まずコンピューターで 1 回回答を得てから、同じ回答をスマートフォンで得ることです。Git と Python 3.11 以降（推奨は 3.13）が必要です。

1. ローカルモデル用に [Ollama](https://ollama.com/download) をインストールするか、クラウドプロバイダーのキーを用意します。
2. クローンしてランチャーを実行します（Windows では `.\run_autoyou.bat`）：

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. http://127.0.0.1:8001/ を開いてサーバーパスワードを決め、**AI & Models** で **Ollama + Agents** とモデルを選び、準備完了まで待ちます。
4. **Chat & History** で短いメッセージを送ります。返信がなければ、ペアリングの前にモデルを直してください。
5. **Connectivity** の **Local access & unlock** で **Turn on the home network with HTTPS after restart** を選んで再起動し、ファイアウォールでポート 8001 を許可します。その下の **Local Pair** パネルに、このコンピューターのアドレスとポートが表示されます。
6. スマートフォンアプリを入れます。コンソールで **Security > Automatic Configuration Setup** を開き、アプリの **Settings** から **Set up your phone** の QR コードを読み取り、**Connect** をタップして **Chat** でメッセージを送ります。

プロファイル、オプション、トラブルシューティングは英語版の[クイックスタート](../../README.md#quick-start)にあります。

## 主な機能

- 自分の AI とチャット。AutoYou はメッセージ数を制限しません。
- リアルタイム音声通話：ローカル音声認識と 30 以上の言語での音声応答。
- Assistant モード：スマートフォン、コンピューター、ブラウザーでウェイクワードを使って呼び出し。
- リモートデスクトップ：スマートフォンからコンピューターを表示・操作。
- ゲームモードと Game Studio：コンピューターのゲームをスマートフォンへ配信、またはオフラインゲームを作成。
- Web アプリ工房と App Builder：エージェントに Web アプリを作らせる、またはリポジトリを取り込む。
- コンピューター上の任意のローカルポートをペアリング済みデバイスと共有。
- メモ、ファイル、コーディング、メディア、ブラウジング、学習などの 48 個の内蔵エージェント。
- MCP 経由で Claude、Codex、Cursor などのコーディングツールから AutoYou を利用。
- 自分で管理する Telegram、Signal、WhatsApp 連携。

## ペアリングとセキュリティ

Local Pair、Bluetooth Pair、Live Pair、ワンタイムコード、Telegram・Signal・WhatsApp 経由の Auto Pair、またはオプションの Cloud Pair でペアリングできます。新規インストールは Secure モードで始まり、ペアリングメッセージはサーバーパスワードから導いた鍵で暗号化されます。Secure Professional では認証アプリのコードも必要です。Secure Professional Maximus は AutoYou が管理するデータも保存時に暗号化します。デスクトップ操作、録画、ファイルアクセスなどの強力な機能は、有効にするまでオフのままです。

## 詳しく（英語）

- [仕組み](../../README.md#how-autoyou-works)
- [エージェント](../../README.md#agents)
- [ペアリング方法](../../README.md#pairing-modes)
- [セキュリティ](../../README.md#security-modes-and-tiers)
- [対応クライアント](../../README.md#supported-clients)
- [FAQ](../../README.md#faq)
- [ドキュメント](../../README.md#documentation)
- [コントリビュート](../../README.md#contributing)

## ライセンス

AutoYou Server は [サーバーライセンス](../../LICENSE) のもとでソースを公開しており、OSI 承認のオープンソースライセンスではありません。個人および教育目的の利用は条件のもとで許可されます。組織での利用や商用利用には別途 [Enterprise 契約](https://www.autoyou.me/enterprise/) が必要です。LICENSE の本文が優先します。

Copyright &copy; 2026 OpenStorey LLC and contributors.
