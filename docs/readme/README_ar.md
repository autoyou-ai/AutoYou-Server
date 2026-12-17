<div dir="rtl">

<div align="center">

[English](../../README.md) · [简体中文](README_zh.md) · [繁體中文](README_zh-TW.md) · [日本語](README_ja.md) · [한국어](README_ko.md) · [हिन्दी](README_hi.md) · [Español](README_es.md) · [Français](README_fr.md) · [Deutsch](README_de.md) · [Português (Brasil)](README_pt-BR.md) · [Русский](README_ru.md) · **العربية**

<img src="../images/logo.png" alt="شعار AutoYou" width="96" />

# AutoYou Server

### خادم الذكاء الاصطناعي الخاص بك، على الحاسوب الذي تملكه بالفعل.

**أنت لست المنتج. أنت المالك.**

[![Public checks](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml/badge.svg?branch=main)](https://github.com/autoyou-ai/AutoYou-Server/actions/workflows/public-checks.yml)
[![Latest release](https://img.shields.io/github/v/release/autoyou-ai/AutoYou-Server?style=flat-square&color=22c55e)](https://github.com/autoyou-ai/AutoYou-Server/releases)
[![Docker image](https://img.shields.io/docker/v/openstorey/autoyou?sort=semver&label=docker&style=flat-square&color=2496ed)](https://hub.docker.com/r/openstorey/autoyou/tags)
[![AutoYou Lite on PyPI](https://img.shields.io/pypi/v/autoyou-lite?label=lite&style=flat-square&color=3775a9)](https://pypi.org/project/autoyou-lite/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](../../requirements/README.md)
[![Built-in agents](https://img.shields.io/badge/built--in_agents-48-f97316?style=flat-square)](../../autoyou_agents/README.md)
[![Source-available license](https://img.shields.io/badge/license-source--available-8B5CF6?style=flat-square)](../../LICENSE)

**[الموقع](https://www.autoyou.me/) · [التطبيقات](https://www.autoyou.me/downloads/) · [المنظومة](https://www.autoyou.me/ecosystem/) · [المجتمع](https://www.autoyou.me/community/)**

</div>

> [!NOTE]
> هذه مقدمة موجزة بالعربية. المرجع الكامل والمحدّث هو [ملف README بالإنجليزية](../../README.md)؛ وعند الاختلاف اتبع النسخة الإنجليزية.

> [!IMPORTANT]
> احصل على AutoYou Server فقط من [autoyou-ai/AutoYou-Server](https://github.com/autoyou-ai/AutoYou-Server) أو [autoyou.me](https://www.autoyou.me/)، واحصل على التطبيقات من روابط المتاجر أدناه. المستودع ذو الاسم المشابه أو ملف README المنسوخ لا يجعل التنزيل رسميًا.

## ماذا يفعل AutoYou

يربط AutoYou Server نموذج ذكاء اصطناعي بالوكلاء والملفات والذاكرة وتطبيقات الويب على حاسوبك العامل بنظام Windows أو macOS أو Linux. يصبح هاتفك واجهته عبر اتصال WebRTC مشفّر. يجب أن يبقى الحاسوب مستيقظًا ويمكن الوصول إليه ما دام الهاتف يستخدمه.

تختار النموذج بمعزل عن طريقة الاتصال. يشغّل Ollama النماذج على حاسوبك؛ أما مزوّد السحابة فيتلقى ما ترسله وفق شروطه وقد يفرض رسومًا. لا يتطلب Local Pair حساب AutoYou. ويساعد Cloud Pair الاختياري المدفوع الأجهزة على إيجاد بعضها عبر الشبكات.

## اختر طريقك

| أريد… | ابدأ بـ |
| --- | --- |
| الدردشة بخصوصية على الهاتف فقط، دون حاسوب | ثبّت تطبيق [iPhone/iPad](https://apps.apple.com/us/app/autoyou/id6760363728) أو [Android](https://play.google.com/store/apps/details?id=com.autoyou.app) وافتح دردشة **Local** بنموذج مدعوم على الجهاز. |
| تشغيل AutoYou على حاسوب Windows أو Mac | ثبّت AutoYou Full الذي يتضمن الخادم من [Microsoft Store](https://apps.microsoft.com/detail/9mw8l2wfw7wv?hl=en-US&gl=US) أو من [التنزيلات](https://www.autoyou.me/downloads/) (Mac). |
| الاستضافة الذاتية من المصدر أو على Linux أو في Docker | اتبع البدء السريع أدناه. |
| استخدام أدوات AutoYou من وكيل البرمجة | راجع [قسم MCP](../../README.md#use-autoyou-from-your-coding-agent) في README الإنجليزي. |

<a id="quick-start"></a>

## البدء السريع (من المصدر)

الهدف: الحصول على إجابة على الحاسوب أولًا، ثم الإجابة نفسها على الهاتف. تحتاج إلى Git وPython 3.11 أو أحدث (يوصى بـ 3.13).

1. ثبّت [Ollama](https://ollama.com/download) للنماذج المحلية، أو جهّز مفتاح مزوّد سحابي.
2. انسخ المستودع وشغّل المشغّل (على Windows استخدم `.\run_autoyou.bat`):

   ```bash
   git clone https://github.com/autoyou-ai/AutoYou-Server.git
   cd AutoYou-Server
   ./run_autoyou.sh
   ```

3. افتح http://127.0.0.1:8001/ واختر كلمة مرور للخادم، ثم في **AI & Models** اختر **Ollama + Agents** ونموذجًا، وانتظر حتى يصبح جاهزًا.
4. في **Chat & History** أرسل رسالة قصيرة. إن لم يصل رد، فأصلح النموذج قبل الإقران.
5. في **Connectivity** ضمن **Local access & unlock** اختر **Turn on the home network with HTTPS after restart** وأعد التشغيل، ثم اسمح بالمنفذ 8001 في الجدار الناري. تعرض لوحة **Local Pair** أسفلها عنوان هذا الحاسوب ومنفذه.
6. ثبّت تطبيق الهاتف. في وحدة التحكم افتح **Security > Automatic Configuration Setup**، وامسح رمز **Set up your phone** من **Settings** في التطبيق، ثم اضغط **Connect** وأرسل رسالة في **Chat**.

الملفات التعريفية والخيارات واستكشاف الأخطاء موجودة في [البدء السريع](../../README.md#quick-start) بالإنجليزية.

## ماذا يمكنك أن تفعل

- الدردشة مع ذكائك الاصطناعي الخاص؛ لا يحدّ AutoYou عدد الرسائل.
- مكالمات صوتية فورية: تعرّف محلي على الكلام وردود منطوقة بأكثر من 30 لغة.
- وضع Assistant: نادِه بكلمة تنبيه على الهاتف أو الحاسوب أو المتصفح.
- سطح المكتب البعيد: اعرض حاسوبك وتحكّم فيه من الهاتف.
- وضع الألعاب وGame Studio: بث ألعاب الحاسوب إلى الهاتف أو إنشاء ألعاب تعمل دون اتصال.
- مصنع تطبيقات الويب وApp Builder: دع وكيلًا يبني تطبيق ويب أو يستورد مستودعًا.
- شارك أي منفذ محلي على الحاسوب مع أجهزتك المقترنة.
- 48 وكيلًا مدمجًا للملاحظات والملفات والبرمجة والوسائط والتصفح والتدريب وغيرها.
- استخدم AutoYou من Claude وCodex وCursor وأدوات برمجة أخرى عبر MCP.
- اتصالات Telegram وSignal وWhatsApp تحت سيطرتك.

## الإقران والأمان

أقرن عبر Local Pair أو Bluetooth Pair أو Live Pair أو رمز لمرة واحدة أو Auto Pair عبر Telegram أو Signal أو WhatsApp، أو عبر Cloud Pair الاختياري. تبدأ التثبيتات الجديدة في وضع Secure: تُشفَّر رسائل الإقران بمفتاح مشتق من كلمة مرور الخادم. يتطلب Secure Professional أيضًا رمز تطبيق المصادقة، ويشفّر Secure Professional Maximus كذلك البيانات التي يديرها AutoYou أثناء التخزين. تبقى الميزات القوية مثل التحكم في سطح المكتب والتسجيل والوصول إلى الملفات معطلة حتى تفعّلها.

## لمعرفة المزيد (بالإنجليزية)

- [كيف يعمل](../../README.md#how-autoyou-works)
- [الوكلاء](../../README.md#agents)
- [طرق الإقران](../../README.md#pairing-modes)
- [الأمان](../../README.md#security-modes-and-tiers)
- [العملاء المدعومون](../../README.md#supported-clients)
- [الأسئلة الشائعة](../../README.md#faq)
- [التوثيق](../../README.md#documentation)
- [المساهمة](../../README.md#contributing)

## الترخيص

الشيفرة المصدرية لـ AutoYou Server متاحة بموجب [ترخيص الخادم](../../LICENSE)، وهو ليس ترخيصًا مفتوح المصدر معتمدًا من OSI. يُسمح بالاستخدام الفردي والتعليمي وفق شروطه؛ ويتطلب الاستخدام المؤسسي أو الاستغلال التجاري [اتفاقية Enterprise](https://www.autoyou.me/enterprise/) منفصلة. يُعتمد نص LICENSE الأصلي.

Copyright &copy; 2026 OpenStorey LLC and contributors.

</div>
