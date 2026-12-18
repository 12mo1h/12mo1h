# ربط بوت ديسكورد (Retro) بـ Retro AI

البوت يفضل زي ما هو. الربط بيشتغل في **آخر خطوة بس**: لما قواعد البوت (دردشة، حقائق السيرفر، قاعدة المعرفة) مالقتش إجابة، بيسأل Retro AI بدل «معرفش».

## التركيب (على الـPC اللي فيه البوت)
1. انسخ `retro_ai_client.py` لـ`core/discord/` في البوت.
2. من جذر البوت: `patch -p1 < retro_chat.patch` (بيعدّل `core/discord/retro_chat.py` بس).
3. شغّل Retro AI الأول: `RETRO_API_KEY=<16+ حرف> RETRO_OWNER_ID=<Discord id بتاعك> python3 web.py`
4. في `.env` بتاع البوت (مش في git):
   ```
   RETRO_AI_KEY=<نفس RETRO_API_KEY>
   RETRO_AI_FOR=owner      # owner = إنت بس (الافتراضي) | everyone
   ```
5. أعد تشغيل البوت.

لو `RETRO_AI_KEY` مش موجود: الربط مقفول ومفيش أي تغيير.

## ملاحظات
- لازم البوت يشتغل على **نفس الجهاز** (أو يوصل لـRetro AI بـTailscale). لو البوت على استضافة (Bot-Hosting) مش هيشوف `127.0.0.1` بتاعك.
- Retro AI هو اللي بيحدد مين الـowner (`RETRO_OWNER_ID`). أي id تاني مستخدم عادي من غير ذاكرة شخصية.
- كلام الناس اللي بتفعّلهم بـ`RETRO_AI_FOR=everyone` بيتسجّل على جهازك في سجلهم. ابقى متأكد إن ده مقبول.
- لو Retro AI واقف أو بطيء: البوت يرجع لإجاباته القديمة (بعد مهلة 90 ثانية).
- الاختبار: `python3 -I test_bridge.py <مسار البوت>` (بيستعمل Retro AI مزيّف).
