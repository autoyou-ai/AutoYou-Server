<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · [繁體中文](README_zh-TW.md) · [日本語](README_ja.md) · [한국어](README_ko.md) · [हिन्दी](README_hi.md) · **Español** · [Français](README_fr.md) · [Deutsch](README_de.md) · [Português (Brasil)](README_pt-BR.md) · [Русский](README_ru.md) · [العربية](README_ar.md)

<img src="../images/logo.png" alt="Logotipo de AutoYou" width="96" />

# AutoYou Server

### Tu propio servidor de IA, en el ordenador que ya tienes.

**No eres el producto. Eres el dueño.**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[Sitio web](https://www.autoyou.me/) · [Apps](https://www.autoyou.me/downloads/) · [Ecosistema](https://www.autoyou.me/ecosystem/) · [Comunidad](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> Esta es una introducción breve en español. El [README en inglés](../../README.md) es la referencia completa y actual; si difieren, sigue la versión en inglés.

> [!IMPORTANT]
> Descarga AutoYou Server solo desde [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) o [autoyou.me](https://www.autoyou.me/), y las apps desde los enlaces de tienda de abajo. Un repositorio con un nombre parecido o un README copiado no hace oficial una descarga.

## Qué hace AutoYou

AutoYou Server conecta un modelo de IA con agentes, archivos, memoria y apps web en tu ordenador con Windows, macOS o Linux. Tu teléfono se convierte en su interfaz mediante una conexión WebRTC cifrada. El ordenador debe seguir encendido y accesible mientras el teléfono lo usa.

Eliges el modelo por separado de la conexión. Ollama ejecuta modelos en tu propio ordenador; un proveedor en la nube recibe lo que le envías según sus condiciones y puede cobrar por ello. Local Pair no necesita cuenta de AutoYou. Cloud Pair, opcional y de pago, ayuda a los dispositivos a encontrarse entre redes.

## Elige tu camino

| Quiero… | Empieza con |
| --- | --- |
| Chatear en privado solo en el teléfono, sin ordenador | Instala la app para [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) o [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) y abre el chat **Local** con un modelo compatible en el dispositivo. |
| Usar AutoYou en mi PC con Windows o Mac | Instala AutoYou Full, que incluye el servidor, desde [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) o [Descargas](https://www.autoyou.me/downloads/) (Mac). |
| Alojarlo yo mismo desde el código, en Linux o en Docker | Sigue el inicio rápido de abajo. |
| Usar las herramientas de AutoYou desde mi agente de programación | Consulta la [sección MCP](../../README.md#use-autoyou-from-your-coding-agent) del README en inglés. |

<a id="quick-start"></a>

## Inicio rápido (desde el código)

Objetivo: obtener primero una respuesta en el ordenador y después la misma respuesta en el teléfono. Necesitas Git y Python 3.11 o posterior (se recomienda 3.13).

1. Instala [Ollama](https://ollama.com/download) para modelos locales, o ten a mano la clave de un proveedor en la nube.
2. Clona y ejecuta el lanzador (en Windows, `.\run_autoyou.bat`):

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. Abre http://127.0.0.1:8001/, elige una contraseña del servidor y, en **AI & Models**, selecciona **Ollama + Agents** y un modelo. Espera a que esté listo.
4. En **Chat & History**, envía un mensaje corto. Si no hay respuesta, arregla el modelo antes de emparejar.
5. En **Connectivity**, dentro de **Local access & unlock**, elige **Turn on the home network with HTTPS after restart** y reinicia; después permite el puerto 8001 en el cortafuegos. El panel **Local Pair** de debajo muestra la dirección y el puerto de este ordenador.
6. Instala la app del teléfono. En la consola abre **Security > Automatic Configuration Setup**, escanea el QR **Set up your phone** desde **Settings** en la app, pulsa **Connect** y envía un mensaje en **Chat**.

Los perfiles, las opciones y la solución de problemas están en el [inicio rápido](../../README.md#quick-start) en inglés.

## Qué puedes hacer

- Chatear con tu propia IA; AutoYou no limita el número de mensajes.
- Llamadas de voz en tiempo real: reconocimiento de voz local y respuestas habladas en más de 30 idiomas.
- Modo Assistant: llámalo con una palabra de activación en el teléfono, el ordenador o el navegador.
- Escritorio remoto: ve y controla tu ordenador desde el teléfono.
- Modo juego y Game Studio: transmite juegos del ordenador al teléfono o crea juegos sin conexión.
- Fábrica de apps web y App Builder: deja que un agente cree una app web o importe un repositorio.
- Comparte cualquier puerto local del ordenador con tus dispositivos emparejados.
- 48 agentes integrados para notas, archivos, programación, medios, navegación, entrenamiento y más.
- Usa AutoYou desde Claude, Codex, Cursor y otras herramientas de programación mediante MCP.
- Conexiones con Telegram, Signal y WhatsApp que tú controlas.

## Emparejamiento y seguridad

Empareja con Local Pair, Bluetooth Pair, Live Pair, un código de un solo uso, Auto Pair a través de Telegram, Signal o WhatsApp, o el Cloud Pair opcional. Las instalaciones nuevas empiezan en modo Secure: los mensajes de emparejamiento se cifran con una clave derivada de la contraseña del servidor. Secure Professional añade un código de autenticador; Secure Professional Maximus además cifra en reposo los datos que gestiona AutoYou. Las funciones potentes, como el control del escritorio, la grabación y el acceso a archivos, siguen desactivadas hasta que las actives.

## Más información (en inglés)

- [Cómo funciona](../../README.md#how-autoyou-works)
- [Agentes](../../README.md#agents)
- [Modos de emparejamiento](../../README.md#pairing-modes)
- [Seguridad](../../README.md#security-modes-and-tiers)
- [Clientes compatibles](../../README.md#supported-clients)
- [Preguntas frecuentes](../../README.md#faq)
- [Documentación](../../README.md#documentation)
- [Contribuir](../../README.md#contributing)

## Licencia

AutoYou Server tiene el código disponible bajo la [licencia del servidor](../../LICENSE); no es una licencia de código abierto aprobada por la OSI. El uso individual y educativo está permitido según sus condiciones; el uso institucional o la explotación comercial requieren un [acuerdo Enterprise](https://www.autoyou.me/enterprise/) aparte. Prevalece el texto de LICENSE.

Copyright &copy; 2026 OpenStorey LLC and contributors.
