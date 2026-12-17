<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · [繁體中文](README_zh-TW.md) · [日本語](README_ja.md) · [한국어](README_ko.md) · [हिन्दी](README_hi.md) · [Español](README_es.md) · [Français](README_fr.md) · [Deutsch](README_de.md) · **Português (Brasil)** · [Русский](README_ru.md) · [العربية](README_ar.md)

<img src="../images/logo.png" alt="Logotipo do AutoYou" width="96" />

# AutoYou Server

### Seu próprio servidor de IA, no computador que você já tem.

**Você não é o produto. Você é o dono.**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[Site](https://www.autoyou.me/) · [Apps](https://www.autoyou.me/downloads/) · [Ecossistema](https://www.autoyou.me/ecosystem/) · [Comunidade](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> Esta é uma introdução curta em português. O [README em inglês](../../README.md) é a referência completa e atual; se houver diferença, siga a versão em inglês.

> [!IMPORTANT]
> Obtenha o AutoYou Server somente em [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) ou [autoyou.me](https://www.autoyou.me/), e os apps pelos links das lojas abaixo. Um repositório com nome parecido ou um README copiado não torna um download oficial.

## O que o AutoYou faz

O AutoYou Server conecta um modelo de IA a agentes, arquivos, memória e apps web no seu computador com Windows, macOS ou Linux. Seu celular vira a interface por meio de uma conexão WebRTC criptografada. O computador precisa ficar ligado e acessível enquanto o celular o usa.

Você escolhe o modelo separadamente da conexão. O Ollama executa modelos no seu próprio computador; um provedor na nuvem recebe o que você envia conforme os termos dele e pode cobrar por isso. O Local Pair não exige conta AutoYou. O Cloud Pair, opcional e pago, ajuda os dispositivos a se encontrarem entre redes.

## Escolha seu caminho

| Eu quero… | Comece por |
| --- | --- |
| Conversar em particular só no celular, sem computador | Instale o app para [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) ou [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) e abra o chat **Local** com um modelo compatível no aparelho. |
| Rodar o AutoYou no meu PC com Windows ou Mac | Instale o AutoYou Full, que inclui o servidor, pela [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) ou em [Downloads](https://www.autoyou.me/downloads/) (Mac). |
| Hospedar eu mesmo a partir do código, no Linux ou no Docker | Siga o início rápido abaixo. |
| Usar as ferramentas do AutoYou no meu agente de programação | Veja a [seção MCP](../../README.md#use-autoyou-from-your-coding-agent) do README em inglês. |

<a id="quick-start"></a>

## Início rápido (a partir do código)

Objetivo: obter primeiro uma resposta no computador e depois a mesma resposta no celular. Você precisa de Git e Python 3.11 ou mais recente (3.13 recomendado).

1. Instale o [Ollama](https://ollama.com/download) para modelos locais ou tenha à mão a chave de um provedor na nuvem.
2. Clone e execute o inicializador (no Windows, `.\run_autoyou.bat`):

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. Abra http://127.0.0.1:8001/, escolha uma senha do servidor e, em **AI & Models**, selecione **Ollama + Agents** e um modelo. Aguarde até ficar pronto.
4. Em **Chat & History**, envie uma mensagem curta. Se não houver resposta, corrija o modelo antes de parear.
5. Em **Connectivity**, dentro de **Local access & unlock**, escolha **Turn on the home network with HTTPS after restart** e reinicie; depois libere a porta 8001 no firewall. O painel **Local Pair** logo abaixo mostra o endereço e a porta deste computador.
6. Instale o app no celular. No console, abra **Security > Automatic Configuration Setup**, escaneie o QR **Set up your phone** pelas **Settings** do app, toque em **Connect** e envie uma mensagem no **Chat**.

Perfis, opções e solução de problemas estão no [início rápido](../../README.md#quick-start) em inglês.

## O que você pode fazer

- Conversar com sua própria IA; o AutoYou não limita o número de mensagens.
- Chamadas de voz em tempo real: reconhecimento de fala local e respostas faladas em mais de 30 idiomas.
- Modo Assistant: chame por uma palavra de ativação no celular, no computador ou no navegador.
- Área de trabalho remota: veja e controle o computador pelo celular.
- Modo de jogo e Game Studio: transmita jogos do computador para o celular ou crie jogos offline.
- Fábrica de apps web e App Builder: deixe um agente criar um app web ou importar um repositório.
- Compartilhe qualquer porta local do computador com seus dispositivos pareados.
- 48 agentes integrados para notas, arquivos, programação, mídia, navegação, treinamento e mais.
- Use o AutoYou no Claude, Codex, Cursor e outras ferramentas de programação via MCP.
- Conexões com Telegram, Signal e WhatsApp sob o seu controle.

## Pareamento e segurança

Pareie com Local Pair, Bluetooth Pair, Live Pair, um código de uso único, Auto Pair via Telegram, Signal ou WhatsApp, ou o Cloud Pair opcional. Novas instalações começam no modo Secure: as mensagens de pareamento são criptografadas com uma chave derivada da senha do servidor. O Secure Professional exige também um código de autenticador; o Secure Professional Maximus ainda criptografa em repouso os dados gerenciados pelo AutoYou. Recursos poderosos, como controle da área de trabalho, gravação e acesso a arquivos, ficam desligados até você ativá-los.

## Saiba mais (em inglês)

- [Como funciona](../../README.md#how-autoyou-works)
- [Agentes](../../README.md#agents)
- [Modos de pareamento](../../README.md#pairing-modes)
- [Segurança](../../README.md#security-modes-and-tiers)
- [Clientes compatíveis](../../README.md#supported-clients)
- [Perguntas frequentes](../../README.md#faq)
- [Documentação](../../README.md#documentation)
- [Contribuir](../../README.md#contributing)

## Licença

O código do AutoYou Server está disponível sob a [licença do servidor](../../LICENSE); ela não é uma licença de código aberto aprovada pela OSI. O uso individual e educacional é permitido nas condições dela; uso institucional ou exploração comercial exigem um [acordo Enterprise](https://www.autoyou.me/enterprise/) separado. Prevalece o texto do LICENSE.

Copyright &copy; 2026 OpenStorey LLC and contributors.
