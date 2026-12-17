<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · [繁體中文](README_zh-TW.md) · [日本語](README_ja.md) · [한국어](README_ko.md) · [हिन्दी](README_hi.md) · [Español](README_es.md) · [Français](README_fr.md) · **Deutsch** · [Português (Brasil)](README_pt-BR.md) · [Русский](README_ru.md) · [العربية](README_ar.md)

<img src="../images/logo.png" alt="AutoYou-Logo" width="96" />

# AutoYou Server

### Dein eigener KI-Server, auf dem Computer, den du schon hast.

**Du bist nicht das Produkt. Du bist der Eigentümer.**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[Website](https://www.autoyou.me/) · [Apps](https://www.autoyou.me/downloads/) · [Ökosystem](https://www.autoyou.me/ecosystem/) · [Community](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> Dies ist eine kurze deutsche Einführung. Die vollständige, aktuelle Referenz ist das [englische README](../../README.md); bei Abweichungen gilt die englische Fassung.

> [!IMPORTANT]
> Beziehe AutoYou Server nur von [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) oder [autoyou.me](https://www.autoyou.me/) und die Apps über die Store-Links unten. Ein ähnlich benanntes Repository oder ein kopiertes README macht einen Download nicht offiziell.

## Was AutoYou macht

AutoYou Server verbindet ein KI-Modell mit Agenten, Dateien, Gedächtnis und Web-Apps auf deinem Windows-, macOS- oder Linux-Computer. Dein Handy wird über eine verschlüsselte WebRTC-Verbindung zur Oberfläche. Solange das Handy ihn nutzt, muss der Computer wach und erreichbar bleiben.

Modell und Verbindung wählst du getrennt. Ollama führt Modelle auf deinem eigenen Computer aus; ein Cloud-Anbieter erhält, was du ihm sendest, zu seinen eigenen Bedingungen und kann dafür Gebühren verlangen. Local Pair braucht kein AutoYou-Konto. Das optionale, kostenpflichtige Cloud Pair hilft Geräten, sich netzwerkübergreifend zu finden.

## Wähle deinen Weg

| Ich möchte … | Starte mit |
| --- | --- |
| Privat nur auf dem Handy chatten, ohne Computer | Installiere die App für [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) oder [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) und öffne den **Local**-Chat mit einem unterstützten On-Device-Modell. |
| AutoYou auf meinem Windows-PC oder Mac betreiben | Installiere AutoYou Full mit integriertem Server aus dem [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) oder von den [Downloads](https://www.autoyou.me/downloads/) (Mac). |
| Selbst hosten aus dem Quellcode, unter Linux oder mit Docker | Folge dem Schnellstart unten. |
| AutoYou-Werkzeuge aus meinem Coding-Agenten nutzen | Siehe den [MCP-Abschnitt](../../README.md#use-autoyou-from-your-coding-agent) im englischen README. |

<a id="quick-start"></a>

## Schnellstart (aus dem Quellcode)

Ziel: zuerst eine Antwort auf dem Computer, dann dieselbe Antwort auf dem Handy. Du brauchst Git und Python 3.11 oder neuer (3.13 empfohlen).

1. Installiere [Ollama](https://ollama.com/download) für lokale Modelle oder halte den Schlüssel eines Cloud-Anbieters bereit.
2. Klonen und den Launcher starten (unter Windows `.\run_autoyou.bat`):

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. Öffne http://127.0.0.1:8001/, wähle ein Server-Passwort und wähle unter **AI & Models** **Ollama + Agents** und ein Modell. Warte, bis es bereit ist.
4. Sende unter **Chat & History** eine kurze Nachricht. Kommt keine Antwort, behebe das Modellproblem vor dem Koppeln.
5. Wähle unter **Connectivity** im Bereich **Local access & unlock** **Turn on the home network with HTTPS after restart** und starte neu; erlaube dann Port 8001 in der Firewall. Das Feld **Local Pair** darunter zeigt Adresse und Port dieses Computers.
6. Installiere die Handy-App. Öffne in der Konsole **Security > Automatic Configuration Setup**, scanne den QR-Code **Set up your phone** über **Settings** in der App, tippe auf **Connect** und sende eine Nachricht in **Chat**.

Profile, Optionen und Fehlerbehebung stehen im englischen [Schnellstart](../../README.md#quick-start).

## Was du tun kannst

- Mit deiner eigenen KI chatten; AutoYou begrenzt die Zahl der Nachrichten nicht.
- Sprachanrufe in Echtzeit: lokale Spracherkennung und gesprochene Antworten in über 30 Sprachen.
- Assistant-Modus: per Aktivierungswort auf Handy, Computer oder im Browser rufen.
- Remotedesktop: den Computer vom Handy aus sehen und steuern.
- Spielmodus und Game Studio: Spiele vom Computer aufs Handy streamen oder Offline-Spiele bauen.
- Web-App-Fabrik und App Builder: einen Agenten eine Web-App bauen oder ein Repository importieren lassen.
- Jeden lokalen Port des Computers mit gekoppelten Geräten teilen.
- 48 integrierte Agenten für Notizen, Dateien, Programmieren, Medien, Browsen, Training und mehr.
- AutoYou über MCP aus Claude, Codex, Cursor und anderen Coding-Werkzeugen nutzen.
- Telegram-, Signal- und WhatsApp-Anbindungen unter deiner Kontrolle.

## Kopplung und Sicherheit

Koppeln per Local Pair, Bluetooth Pair, Live Pair, Einmalcode, Auto Pair über Telegram, Signal oder WhatsApp oder über das optionale Cloud Pair. Neue Installationen starten im Secure-Modus: Kopplungsnachrichten werden mit einem aus dem Server-Passwort abgeleiteten Schlüssel verschlüsselt. Secure Professional verlangt zusätzlich einen Authenticator-Code; Secure Professional Maximus verschlüsselt außerdem die von AutoYou verwalteten Daten im Ruhezustand. Mächtige Funktionen wie Desktopsteuerung, Aufnahme und Dateizugriff bleiben aus, bis du sie einschaltest.

## Mehr erfahren (auf Englisch)

- [Funktionsweise](../../README.md#how-autoyou-works)
- [Agenten](../../README.md#agents)
- [Kopplungsarten](../../README.md#pairing-modes)
- [Sicherheit](../../README.md#security-modes-and-tiers)
- [Unterstützte Clients](../../README.md#supported-clients)
- [FAQ](../../README.md#faq)
- [Dokumentation](../../README.md#documentation)
- [Mitwirken](../../README.md#contributing)

## Lizenz

Der Quellcode von AutoYou Server ist unter der [Server-Lizenz](../../LICENSE) verfügbar; sie ist keine von der OSI anerkannte Open-Source-Lizenz. Private und Bildungsnutzung ist unter ihren Bedingungen erlaubt; institutionelle Nutzung oder kommerzielle Verwertung erfordern eine gesonderte [Enterprise-Vereinbarung](https://www.autoyou.me/enterprise/). Maßgeblich ist der Text von LICENSE.

Copyright &copy; 2026 OpenStorey LLC and contributors.
