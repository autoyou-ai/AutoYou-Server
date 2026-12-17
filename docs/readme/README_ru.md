<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · [繁體中文](README_zh-TW.md) · [日本語](README_ja.md) · [한국어](README_ko.md) · [हिन्दी](README_hi.md) · [Español](README_es.md) · [Français](README_fr.md) · [Deutsch](README_de.md) · [Português (Brasil)](README_pt-BR.md) · **Русский** · [العربية](README_ar.md)

<img src="../images/logo.png" alt="Логотип AutoYou" width="96" />

# AutoYou Server

### Ваш собственный ИИ-сервер на компьютере, который у вас уже есть.

**Вы не продукт. Вы владелец.**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[Сайт](https://www.autoyou.me/) · [Приложения](https://www.autoyou.me/downloads/) · [Экосистема](https://www.autoyou.me/ecosystem/) · [Сообщество](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> Это краткое введение на русском языке. Полное и актуальное описание — в [README на английском](../../README.md); если они расходятся, ориентируйтесь на английскую версию.

> [!IMPORTANT]
> Получайте AutoYou Server только из [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) или с [autoyou.me](https://www.autoyou.me/), а приложения — по ссылкам на магазины ниже. Репозиторий с похожим названием или скопированный README не делает загрузку официальной.

## Что делает AutoYou

AutoYou Server связывает ИИ-модель с агентами, файлами, памятью и веб-приложениями на вашем компьютере с Windows, macOS или Linux. Телефон становится его интерфейсом через зашифрованное соединение WebRTC. Пока телефон им пользуется, компьютер должен оставаться включённым и доступным.

Модель и способ подключения выбираются отдельно. Ollama запускает модели на вашем компьютере; облачный провайдер получает отправленное вами на своих условиях и может взимать плату. Для Local Pair не нужна учётная запись AutoYou. Необязательный платный Cloud Pair помогает устройствам находить друг друга в разных сетях.

## Выберите путь

| Я хочу… | Начните с |
| --- | --- |
| Приватно общаться только на телефоне, без компьютера | Установите приложение для [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) или [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) и откройте чат **Local** с поддерживаемой моделью на устройстве. |
| Запустить AutoYou на ПК с Windows или на Mac | Установите AutoYou Full со встроенным сервером из [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) или со страницы [загрузок](https://www.autoyou.me/downloads/) (Mac). |
| Развернуть самому из исходников, на Linux или в Docker | Следуйте быстрому старту ниже. |
| Пользоваться инструментами AutoYou из агента для программирования | См. [раздел MCP](../../README.md#use-autoyou-from-your-coding-agent) в английском README. |

<a id="quick-start"></a>

## Быстрый старт (из исходников)

Цель: сначала получить ответ на компьютере, затем тот же ответ на телефоне. Нужны Git и Python 3.11 или новее (рекомендуется 3.13).

1. Установите [Ollama](https://ollama.com/download) для локальных моделей или подготовьте ключ облачного провайдера.
2. Клонируйте репозиторий и запустите лаунчер (в Windows — `.\run_autoyou.bat`):

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. Откройте http://127.0.0.1:8001/, задайте пароль сервера, затем в **AI & Models** выберите **Ollama + Agents** и модель. Дождитесь её готовности.
4. В **Chat & History** отправьте короткое сообщение. Если ответа нет, исправьте модель до сопряжения.
5. В **Connectivity** в разделе **Local access & unlock** выберите **Turn on the home network with HTTPS after restart** и перезапустите; затем разрешите порт 8001 в брандмауэре. Панель **Local Pair** ниже показывает адрес и порт этого компьютера.
6. Установите приложение на телефон. В консоли откройте **Security > Automatic Configuration Setup**, отсканируйте QR-код **Set up your phone** в **Settings** приложения, нажмите **Connect** и отправьте сообщение в **Chat**.

Профили, параметры и устранение неполадок описаны в английском [быстром старте](../../README.md#quick-start).

## Что можно делать

- Общаться со своим ИИ; AutoYou не ограничивает число сообщений.
- Голосовые звонки в реальном времени: локальное распознавание речи и озвученные ответы более чем на 30 языках.
- Режим Assistant: вызов по слову активации на телефоне, компьютере или в браузере.
- Удалённый рабочий стол: видеть компьютер и управлять им с телефона.
- Игровой режим и Game Studio: трансляция игр с компьютера на телефон или создание офлайн-игр.
- Фабрика веб-приложений и App Builder: агент создаёт веб-приложение или импортирует репозиторий.
- Общий доступ к любому локальному порту компьютера для сопряжённых устройств.
- 48 встроенных агентов для заметок, файлов, программирования, медиа, браузинга, обучения и не только.
- Использование AutoYou из Claude, Codex, Cursor и других инструментов через MCP.
- Подключения к Telegram, Signal и WhatsApp под вашим контролем.

## Сопряжение и безопасность

Сопрягайте устройства через Local Pair, Bluetooth Pair, Live Pair, одноразовый код, Auto Pair через Telegram, Signal или WhatsApp либо через необязательный Cloud Pair. Новые установки запускаются в режиме Secure: сообщения сопряжения шифруются ключом, выведенным из пароля сервера. Secure Professional дополнительно требует код аутентификатора; Secure Professional Maximus также шифрует хранимые данные, которыми управляет AutoYou. Мощные функции — управление рабочим столом, запись, доступ к файлам — выключены, пока вы их не включите.

## Подробнее (на английском)

- [Как это работает](../../README.md#how-autoyou-works)
- [Агенты](../../README.md#agents)
- [Способы сопряжения](../../README.md#pairing-modes)
- [Безопасность](../../README.md#security-modes-and-tiers)
- [Поддерживаемые клиенты](../../README.md#supported-clients)
- [Вопросы и ответы](../../README.md#faq)
- [Документация](../../README.md#documentation)
- [Участие](../../README.md#contributing)

## Лицензия

Исходный код AutoYou Server доступен по [лицензии сервера](../../LICENSE); это не одобренная OSI лицензия с открытым исходным кодом. Личное и образовательное использование разрешено на её условиях; для использования в организациях или коммерческой эксплуатации нужно отдельное [соглашение Enterprise](https://www.autoyou.me/enterprise/). Определяющим является текст LICENSE.

Copyright &copy; 2026 OpenStorey LLC and contributors.
