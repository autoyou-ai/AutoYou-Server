<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · [繁體中文](README_zh-TW.md) · [日本語](README_ja.md) · [한국어](README_ko.md) · [हिन्दी](README_hi.md) · [Español](README_es.md) · **Français** · [Deutsch](README_de.md) · [Português (Brasil)](README_pt-BR.md) · [Русский](README_ru.md) · [العربية](README_ar.md)

<img src="../images/logo.png" alt="Logo AutoYou" width="96" />

# AutoYou Server

### Votre propre serveur d'IA, sur l'ordinateur que vous possédez déjà.

**Vous n'êtes pas le produit. Vous êtes le propriétaire.**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[Site web](https://www.autoyou.me/) · [Applications](https://www.autoyou.me/downloads/) · [Écosystème](https://www.autoyou.me/ecosystem/) · [Communauté](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> Ceci est une brève présentation en français. Le [README en anglais](../../README.md) est la référence complète et à jour ; en cas de différence, suivez la version anglaise.

> [!IMPORTANT]
> Procurez-vous AutoYou Server uniquement depuis [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) ou [autoyou.me](https://www.autoyou.me/), et les applications via les liens des boutiques ci-dessous. Un dépôt au nom similaire ou un README copié ne rend pas un téléchargement officiel.

## Ce que fait AutoYou

AutoYou Server relie un modèle d'IA aux agents, fichiers, mémoire et applications web de votre ordinateur Windows, macOS ou Linux. Votre téléphone en devient l'interface grâce à une liaison WebRTC chiffrée. L'ordinateur doit rester allumé et joignable tant que le téléphone l'utilise.

Vous choisissez le modèle indépendamment de la connexion. Ollama exécute les modèles sur votre propre ordinateur ; un fournisseur cloud reçoit ce que vous lui envoyez selon ses propres conditions et peut facturer. Local Pair ne nécessite aucun compte AutoYou. Cloud Pair, optionnel et payant, aide les appareils à se trouver d'un réseau à l'autre.

## Choisissez votre parcours

| Je veux… | Commencez par |
| --- | --- |
| Discuter en privé sur mon téléphone, sans ordinateur | Installez l'application [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) ou [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) et ouvrez le chat **Local** avec un modèle embarqué compatible. |
| Faire tourner AutoYou sur mon PC Windows ou mon Mac | Installez AutoYou Full, qui inclut le serveur, depuis le [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) ou les [Téléchargements](https://www.autoyou.me/downloads/) (Mac). |
| L'héberger moi-même depuis les sources, sous Linux ou avec Docker | Suivez le démarrage rapide ci-dessous. |
| Utiliser les outils AutoYou depuis mon agent de code | Voir la [section MCP](../../README.md#use-autoyou-from-your-coding-agent) du README en anglais. |

<a id="quick-start"></a>

## Démarrage rapide (depuis les sources)

Objectif : obtenir d'abord une réponse sur l'ordinateur, puis la même réponse sur le téléphone. Il vous faut Git et Python 3.11 ou plus récent (3.13 recommandé).

1. Installez [Ollama](https://ollama.com/download) pour les modèles locaux, ou préparez la clé d'un fournisseur cloud.
2. Clonez puis lancez le lanceur (sous Windows, `.\run_autoyou.bat`) :

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. Ouvrez http://127.0.0.1:8001/, choisissez un mot de passe serveur, puis dans **AI & Models** sélectionnez **Ollama + Agents** et un modèle. Attendez qu'il soit prêt.
4. Dans **Chat & History**, envoyez un court message. Sans réponse, réglez le modèle avant d'appairer.
5. Dans **Connectivity**, sous **Local access & unlock**, choisissez **Turn on the home network with HTTPS after restart** et redémarrez, puis autorisez le port 8001 dans le pare-feu. Le panneau **Local Pair** situé dessous affiche l'adresse et le port de cet ordinateur.
6. Installez l'application mobile. Dans la console, ouvrez **Security > Automatic Configuration Setup**, scannez le QR **Set up your phone** depuis **Settings** dans l'application, touchez **Connect** et envoyez un message dans **Chat**.

Les profils, options et le dépannage se trouvent dans le [démarrage rapide](../../README.md#quick-start) en anglais.

## Ce que vous pouvez faire

- Discuter avec votre propre IA ; AutoYou ne limite pas le nombre de messages.
- Appels vocaux en temps réel : reconnaissance vocale locale et réponses parlées dans plus de 30 langues.
- Mode Assistant : appelez-le par un mot d'activation sur le téléphone, l'ordinateur ou le navigateur.
- Bureau à distance : voyez et contrôlez votre ordinateur depuis le téléphone.
- Mode jeu et Game Studio : diffusez les jeux de l'ordinateur vers le téléphone ou créez des jeux hors ligne.
- Fabrique d'applications web et App Builder : laissez un agent créer une application web ou importer un dépôt.
- Partagez n'importe quel port local de l'ordinateur avec vos appareils appairés.
- 48 agents intégrés pour les notes, les fichiers, le code, les médias, la navigation, l'entraînement et plus.
- Utilisez AutoYou depuis Claude, Codex, Cursor et d'autres outils de code via MCP.
- Connexions Telegram, Signal et WhatsApp que vous contrôlez.

## Appairage et sécurité

Appairez avec Local Pair, Bluetooth Pair, Live Pair, un code à usage unique, Auto Pair via Telegram, Signal ou WhatsApp, ou le Cloud Pair optionnel. Les nouvelles installations démarrent en mode Secure : les messages d'appairage sont chiffrés avec une clé dérivée du mot de passe serveur. Secure Professional ajoute un code d'authentification ; Secure Professional Maximus chiffre aussi au repos les données gérées par AutoYou. Les fonctions puissantes, comme le contrôle du bureau, l'enregistrement et l'accès aux fichiers, restent désactivées tant que vous ne les activez pas.

## En savoir plus (en anglais)

- [Fonctionnement](../../README.md#how-autoyou-works)
- [Agents](../../README.md#agents)
- [Modes d'appairage](../../README.md#pairing-modes)
- [Sécurité](../../README.md#security-modes-and-tiers)
- [Clients pris en charge](../../README.md#supported-clients)
- [FAQ](../../README.md#faq)
- [Documentation](../../README.md#documentation)
- [Contribuer](../../README.md#contributing)

## Licence

Le code d'AutoYou Server est disponible sous la [licence du serveur](../../LICENSE) ; ce n'est pas une licence open source approuvée par l'OSI. L'usage individuel et éducatif est autorisé selon ses conditions ; l'usage institutionnel ou l'exploitation commerciale nécessitent un [accord Enterprise](https://www.autoyou.me/enterprise/) distinct. Le texte de LICENSE fait foi.

Copyright &copy; 2026 OpenStorey LLC and contributors.
