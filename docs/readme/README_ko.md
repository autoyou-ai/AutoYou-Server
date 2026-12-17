<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · [繁體中文](README_zh-TW.md) · [日本語](README_ja.md) · **한국어** · [हिन्दी](README_hi.md) · [Español](README_es.md) · [Français](README_fr.md) · [Deutsch](README_de.md) · [Português (Brasil)](README_pt-BR.md) · [Русский](README_ru.md) · [العربية](README_ar.md)

<img src="../images/logo.png" alt="AutoYou 로고" width="96" />

# AutoYou Server

### 이미 가진 컴퓨터에서 돌아가는 나만의 AI 서버.

**당신은 상품이 아닙니다. 주인입니다.**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[웹사이트](https://www.autoyou.me/) · [앱](https://www.autoyou.me/downloads/) · [에코시스템](https://www.autoyou.me/ecosystem/) · [커뮤니티](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> 이 문서는 짧은 한국어 소개입니다. 완전하고 최신인 내용은 [영어 README](../../README.md)에 있습니다. 내용이 다르면 영어 버전을 따르세요.

> [!IMPORTANT]
> AutoYou Server는 [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) 또는 [autoyou.me](https://www.autoyou.me/)에서만 받고, 앱은 아래 스토어 링크에서 받으세요. 비슷한 이름의 저장소나 복사된 README는 공식 배포가 아닙니다.

## AutoYou로 할 수 있는 일

AutoYou Server는 AI 모델을 Windows, macOS, Linux 컴퓨터의 에이전트, 파일, 메모리, 웹 앱과 연결합니다. 휴대폰은 암호화된 WebRTC 연결로 그 인터페이스가 됩니다. 휴대폰이 사용하는 동안 컴퓨터는 깨어 있고 접근 가능해야 합니다.

모델과 연결 방식은 따로 고릅니다. Ollama는 내 컴퓨터에서 모델을 실행합니다. 클라우드 제공업체는 보낸 내용을 자체 약관에 따라 받으며 요금이 부과될 수 있습니다. Local Pair에는 AutoYou 계정이 필요 없습니다. 선택 사항인 유료 Cloud Pair는 네트워크를 넘어 기기끼리 찾도록 돕습니다.

## 경로 선택

| 하고 싶은 일 | 시작하기 |
| --- | --- |
| 컴퓨터 없이 휴대폰에서만 비공개로 채팅 | [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) 또는 [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) 앱을 설치하고 지원되는 온디바이스 모델로 **Local** 채팅을 엽니다. |
| Windows PC 또는 Mac에서 AutoYou 실행 | 서버가 포함된 AutoYou Full을 [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) 또는 [다운로드](https://www.autoyou.me/downloads/)(Mac)에서 설치합니다. |
| 소스, Linux 또는 Docker로 직접 호스팅 | 아래 빠른 시작을 따르세요. |
| 코딩 에이전트에서 AutoYou 도구 사용 | 영어 README의 [MCP 섹션](../../README.md#use-autoyou-from-your-coding-agent)을 참고하세요. |

<a id="quick-start"></a>

## 빠른 시작 (소스)

목표: 먼저 컴퓨터에서 답변을 한 번 받고, 같은 답변을 휴대폰에서 받는 것입니다. Git과 Python 3.11 이상(3.13 권장)이 필요합니다.

1. 로컬 모델용 [Ollama](https://ollama.com/download)를 설치하거나 클라우드 제공업체 키를 준비합니다.
2. 복제한 뒤 런처를 실행합니다(Windows에서는 `.\run_autoyou.bat`):

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. http://127.0.0.1:8001/ 을 열어 서버 비밀번호를 정하고, **AI & Models**에서 **Ollama + Agents**와 모델을 선택한 뒤 준비될 때까지 기다립니다.
4. **Chat & History**에서 짧은 메시지를 보냅니다. 답이 없으면 페어링 전에 모델부터 해결하세요.
5. **Connectivity**의 **Local access & unlock**에서 **Turn on the home network with HTTPS after restart**를 선택해 다시 시작한 뒤, 방화벽에서 8001 포트를 허용합니다. 아래 **Local Pair** 패널에 이 컴퓨터의 주소와 포트가 표시됩니다.
6. 휴대폰 앱을 설치합니다. 콘솔에서 **Security > Automatic Configuration Setup**을 열고, 앱의 **Settings**에서 **Set up your phone** QR 코드를 스캔한 뒤 **Connect**를 누르고 **Chat**에서 메시지를 보냅니다.

프로필, 옵션, 문제 해결은 영어 [빠른 시작](../../README.md#quick-start)에 있습니다.

## 주요 기능

- 내 AI와 채팅. AutoYou는 메시지 수를 제한하지 않습니다.
- 실시간 음성 통화: 로컬 음성 인식과 30개 이상 언어의 음성 응답.
- Assistant 모드: 휴대폰, 컴퓨터, 브라우저에서 호출어로 부르기.
- 원격 데스크톱: 휴대폰에서 컴퓨터를 보고 제어.
- 게임 모드와 Game Studio: 컴퓨터 게임을 휴대폰으로 스트리밍하거나 오프라인 게임 제작.
- 웹 앱 공장과 App Builder: 에이전트가 웹 앱을 만들거나 저장소를 가져와 빌드.
- 컴퓨터의 아무 로컬 포트나 페어링된 기기와 공유.
- 노트, 파일, 코딩, 미디어, 브라우징, 학습 등을 위한 48개의 기본 에이전트.
- MCP로 Claude, Codex, Cursor 같은 코딩 도구에서 AutoYou 사용.
- 직접 관리하는 Telegram, Signal, WhatsApp 연동.

## 페어링과 보안

Local Pair, Bluetooth Pair, Live Pair, 일회용 코드, Telegram·Signal·WhatsApp을 통한 Auto Pair, 또는 선택 사항인 Cloud Pair로 페어링할 수 있습니다. 새 설치는 Secure 모드로 시작하며, 페어링 메시지는 서버 비밀번호에서 파생된 키로 암호화됩니다. Secure Professional은 인증 앱 코드를 추가로 요구하고, Secure Professional Maximus는 AutoYou가 관리하는 데이터도 저장 시 암호화합니다. 데스크톱 제어, 녹화, 파일 접근 같은 강력한 기능은 켜기 전까지 꺼져 있습니다.

## 더 알아보기 (영어)

- [작동 방식](../../README.md#how-autoyou-works)
- [에이전트](../../README.md#agents)
- [페어링 방식](../../README.md#pairing-modes)
- [보안](../../README.md#security-modes-and-tiers)
- [지원 클라이언트](../../README.md#supported-clients)
- [FAQ](../../README.md#faq)
- [문서](../../README.md#documentation)
- [기여하기](../../README.md#contributing)

## 라이선스

AutoYou Server는 [서버 라이선스](../../LICENSE)에 따라 소스를 공개하며, OSI 승인 오픈 소스 라이선스가 아닙니다. 개인 및 교육용 사용은 조건에 따라 허용됩니다. 기관 사용이나 상업적 이용에는 별도의 [Enterprise 계약](https://www.autoyou.me/enterprise/)이 필요합니다. LICENSE 원문이 우선합니다.

Copyright &copy; 2026 OpenStorey LLC and contributors.
