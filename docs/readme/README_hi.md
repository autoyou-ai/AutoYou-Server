<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · [繁體中文](README_zh-TW.md) · [日本語](README_ja.md) · [한국어](README_ko.md) · **हिन्दी** · [Español](README_es.md) · [Français](README_fr.md) · [Deutsch](README_de.md) · [Português (Brasil)](README_pt-BR.md) · [Русский](README_ru.md) · [العربية](README_ar.md)

<img src="../images/logo.png" alt="AutoYou लोगो" width="96" />

# AutoYou Server

### आपका अपना AI सर्वर, उसी कंप्यूटर पर जो आपके पास पहले से है।

**आप उत्पाद नहीं हैं। आप मालिक हैं।**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[वेबसाइट](https://www.autoyou.me/) · [ऐप्स](https://www.autoyou.me/downloads/) · [इकोसिस्टम](https://www.autoyou.me/ecosystem/) · [कम्युनिटी](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> यह हिन्दी में एक छोटा परिचय है। पूरी और ताज़ा जानकारी [अंग्रेज़ी README](../../README.md) में है; दोनों में अंतर हो तो अंग्रेज़ी संस्करण मानें।

> [!IMPORTANT]
> AutoYou Server केवल [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) या [autoyou.me](https://www.autoyou.me/) से लें, और ऐप नीचे दिए स्टोर लिंक से लें। मिलते-जुलते नाम वाली रिपॉज़िटरी या कॉपी किया गया README किसी डाउनलोड को आधिकारिक नहीं बनाता।

## AutoYou क्या करता है

AutoYou Server एक AI मॉडल को आपके Windows, macOS या Linux कंप्यूटर पर एजेंट, फ़ाइलों, मेमोरी और वेब ऐप्स से जोड़ता है। एन्क्रिप्टेड WebRTC कनेक्शन के ज़रिए आपका फ़ोन इसका इंटरफ़ेस बनता है। जब तक फ़ोन इसका उपयोग करे, कंप्यूटर जागा हुआ और पहुँच में रहना चाहिए।

मॉडल और कनेक्शन अलग-अलग चुने जाते हैं। Ollama आपके अपने कंप्यूटर पर मॉडल चलाता है; क्लाउड प्रदाता आपका भेजा हुआ अपनी शर्तों के तहत प्राप्त करता है और शुल्क ले सकता है। Local Pair के लिए AutoYou खाते की ज़रूरत नहीं है। वैकल्पिक सशुल्क Cloud Pair अलग-अलग नेटवर्क पर डिवाइसों को एक-दूसरे को खोजने में मदद करता है।

## अपना रास्ता चुनें

| मैं चाहता/चाहती हूँ… | यहाँ से शुरू करें |
| --- | --- |
| बिना कंप्यूटर, सिर्फ़ फ़ोन पर निजी चैट | [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) या [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) ऐप इंस्टॉल करें और समर्थित ऑन-डिवाइस मॉडल के साथ **Local** चैट खोलें। |
| अपने Windows PC या Mac पर AutoYou चलाना | सर्वर सहित AutoYou Full को [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) या [डाउनलोड](https://www.autoyou.me/downloads/) (Mac) से इंस्टॉल करें। |
| सोर्स, Linux या Docker से खुद होस्ट करना | नीचे दिए क्विक स्टार्ट का पालन करें। |
| कोडिंग एजेंट से AutoYou टूल इस्तेमाल करना | अंग्रेज़ी README का [MCP अनुभाग](../../README.md#use-autoyou-from-your-coding-agent) देखें। |

<a id="quick-start"></a>

## क्विक स्टार्ट (सोर्स से)

लक्ष्य: पहले कंप्यूटर पर एक जवाब पाना, फिर वही जवाब फ़ोन पर। आपको Git और Python 3.11 या नया (3.13 सुझाया गया) चाहिए।

1. लोकल मॉडल के लिए [Ollama](https://ollama.com/download) इंस्टॉल करें, या क्लाउड प्रदाता की कुंजी तैयार रखें।
2. क्लोन करें और लॉन्चर चलाएँ (Windows पर `.\run_autoyou.bat`):

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. http://127.0.0.1:8001/ खोलें, सर्वर पासवर्ड चुनें, फिर **AI & Models** में **Ollama + Agents** और एक मॉडल चुनें। उसके तैयार होने तक रुकें।
4. **Chat & History** में एक छोटा संदेश भेजें। जवाब न आए तो पेयर करने से पहले मॉडल ठीक करें।
5. **Connectivity** में **Local access & unlock** के अंतर्गत **Turn on the home network with HTTPS after restart** चुनें और रीस्टार्ट करें, फिर फ़ायरवॉल में पोर्ट 8001 की अनुमति दें। नीचे का **Local Pair** पैनल इस कंप्यूटर का पता और पोर्ट दिखाता है।
6. फ़ोन ऐप इंस्टॉल करें। कंसोल में **Security > Automatic Configuration Setup** खोलें, ऐप की **Settings** से **Set up your phone** QR स्कैन करें, **Connect** दबाएँ और **Chat** में संदेश भेजें।

प्रोफ़ाइल, विकल्प और समस्या-निवारण अंग्रेज़ी [क्विक स्टार्ट](../../README.md#quick-start) में हैं।

## आप क्या कर सकते हैं

- अपने AI से चैट करें; AutoYou संदेशों की संख्या सीमित नहीं करता।
- रीयल-टाइम वॉइस कॉल: लोकल स्पीच रिकग्निशन और 30+ भाषाओं में बोले गए जवाब।
- Assistant मोड: फ़ोन, कंप्यूटर या ब्राउज़र पर वेक वर्ड से बुलाएँ।
- रिमोट डेस्कटॉप: फ़ोन से अपना कंप्यूटर देखें और नियंत्रित करें।
- गेम मोड और Game Studio: कंप्यूटर के गेम फ़ोन पर स्ट्रीम करें या ऑफ़लाइन गेम बनाएँ।
- वेब ऐप फ़ैक्टरी और App Builder: एजेंट से वेब ऐप बनवाएँ या कोई रिपॉज़िटरी आयात करें।
- कंप्यूटर का कोई भी लोकल पोर्ट पेयर किए गए डिवाइसों के साथ साझा करें।
- नोट्स, फ़ाइलें, कोडिंग, मीडिया, ब्राउज़िंग, ट्रेनिंग आदि के लिए 48 बिल्ट-इन एजेंट।
- MCP के ज़रिए Claude, Codex, Cursor जैसे कोडिंग टूल से AutoYou का उपयोग।
- आपके नियंत्रण वाले Telegram, Signal और WhatsApp कनेक्शन।

## पेयरिंग और सुरक्षा

Local Pair, Bluetooth Pair, Live Pair, एक-बार के कोड, Telegram, Signal या WhatsApp के ज़रिए Auto Pair, या वैकल्पिक Cloud Pair से पेयर करें। नई इंस्टॉलेशन Secure मोड में शुरू होती है: पेयरिंग संदेश सर्वर पासवर्ड से बनी कुंजी से एन्क्रिप्ट होते हैं। Secure Professional में ऑथेंटिकेटर कोड भी चाहिए; Secure Professional Maximus AutoYou द्वारा प्रबंधित डेटा को भी स्टोरेज में एन्क्रिप्ट करता है। डेस्कटॉप नियंत्रण, रिकॉर्डिंग और फ़ाइल एक्सेस जैसी शक्तिशाली सुविधाएँ आपके चालू करने तक बंद रहती हैं।

## और जानें (अंग्रेज़ी में)

- [यह कैसे काम करता है](../../README.md#how-autoyou-works)
- [एजेंट](../../README.md#agents)
- [पेयरिंग तरीके](../../README.md#pairing-modes)
- [सुरक्षा](../../README.md#security-modes-and-tiers)
- [समर्थित क्लाइंट](../../README.md#supported-clients)
- [FAQ](../../README.md#faq)
- [दस्तावेज़](../../README.md#documentation)
- [योगदान](../../README.md#contributing)

## लाइसेंस

AutoYou Server [सर्वर लाइसेंस](../../LICENSE) के तहत सोर्स-उपलब्ध है; यह OSI-स्वीकृत ओपन-सोर्स लाइसेंस नहीं है। व्यक्तिगत और शैक्षिक उपयोग इसकी शर्तों के तहत अनुमत है; संस्थागत उपयोग या व्यावसायिक उपयोग के लिए अलग [Enterprise अनुबंध](https://www.autoyou.me/enterprise/) चाहिए। LICENSE का मूल पाठ ही मान्य है।

Copyright &copy; 2026 OpenStorey LLC and contributors.
