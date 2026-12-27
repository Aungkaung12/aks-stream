# AKS STREAM 👑

မြန်မာစာတန်းထိုး 2D/3D Donghua + AI Anime ကြည့်ရန် PWA (ဖုန်း Chrome မှ Install လုပ်နိုင်)။
Frontend = GitHub Pages (Free) · Backend = Render (Free) · Database/Auth = Firebase (Free)

```
AKS-STREAM/
├── (root)/        → GitHub Pages သို့ တင်ရန် (index.html, style.css, app.js, manifest.json, sw.js, icons/)
├── backend/         → Render သို့ Deploy ရန် (app.py, requirements.txt, Dockerfile, .env.example)
├── firestore.rules  → Firebase Console တွင် Publish ရန်
└── storage.rules    → Firebase Storage Rules တွင် Publish ရန်
```

## ၁။ Firebase ပြင်ဆင်ရန်
1. Firebase Console → project `aks-stream` → **Authentication → Sign-in method → Email/Password ကို Enable** လုပ်ပါ။
2. **Firestore Database** ဖန်တီးပါ (Production mode)။
3. Firestore → **Rules** tab တွင် `firestore.rules` ဖိုင်ထဲက စာအားလုံး ကူးထည့်ပြီး **Publish** လုပ်ပါ။
3b. **Storage** ကို ဖွင့်ပါ (Get started) ပြီးလျှင် Storage → **Rules** tab တွင် `storage.rules` ဖိုင်ထဲက စာအားလုံး ကူးထည့်ပြီး **Publish** လုပ်ပါ။ ဒါမှ Owner Panel က Thumbnail ပုံနဲ့ Video ဖိုင် တိုက်ရိုက်တင်လို့ရမည်။ (Free quota: သိမ်းဆည်းမှု ~5GB, တစ်နေ့ download ~1GB — ကျော်လျှင် OK.ru/VK Embed Link သုံးပါ။)
4. Owner အကောင့်ကို App ထဲမှ ပုံမှန် Sign Up ဖြင့် ဖောက်ပါ။ Owner Panel သည် သတ်မှတ်ထားသော Owner UID နှင့် ကိုက်ညီမှသာ ပေါ်မည် (ကုဒ်ထဲတွင် password မပါပါ)။

## ၂။ Frontend (GitHub Pages)
1. GitHub repo အသစ်ဖောက်ပြီး `(root)/` ထဲက ဖိုင်အားလုံးကို repo root သို့ တင်ပါ။
2. Repo → Settings → Pages → Branch: `main` / root → Save။
3. ရလာသော `https://<username>.github.io/<repo>/` link ကို ဖုန်း Chrome ဖြင့်ဖွင့်ပြီး **Install App** နှိပ်ပါ။

## ၃။ Backend (Render Free)
1. Render.com → New → **Web Service** → repo ချိတ်ပြီး Root Directory = `backend`, Runtime = **Docker** ရွေးပါ။
2. Environment Variables များ ထည့်ပါ (`backend/.env.example` ကြည့်ပါ):
   - `GEMINI_API_KEY` — Google AI Studio မှ Free key
   - `TELEGRAM_BOT_TOKEN` — BotFather မှ token
   - `OWNER_TG_ID` — Owner Telegram ID
   - `WEBHOOK_SECRET` — ကိုယ်တိုင်သတ်မှတ်သော လျှို့ဝှက်စာသား (MacroDroid တွင်လည်း တူညီစွာ ထည့်ရမည်)
   - `FIREBASE_SERVICE_ACCOUNT_JSON` — Firebase Console → Project settings → Service accounts → Generate new private key → JSON စာသားတစ်ခုလုံး
   - (ရွေးချယ်နိုင်) `ENABLE_TELETHON=1`, `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `SPLIT_MINUTES=10`
3. Deploy ပြီးလျှင် `https://<service>.onrender.com/health` ဖွင့်စစ်ပါ။
4. App ထဲ Owner Panel → Settings → **Backend URL** တွင် Render URL ထည့်သိမ်းပါ။ KPay/WavePay နံပါတ်/နာမည်များကိုလည်း ထိုနေရာတွင် ထည့်ပါ။

> Render Free သည် မသုံးလျှင် အိပ်ပျော်တတ်သည် — ပထမဆုံး request တွင် စက္ကန့် ၃၀ ခန့် ကြာနိုင်သည်။

## ၄။ MacroDroid (ငွေဝင်အကြောင်းကြား Auto)
Owner ဖုန်းတွင် MacroDroid ဖြင့်:
- Trigger: **Notification Received** — KBZPay / WavePay app များ
- Action: **HTTP Request (POST)** → `https://<service>.onrender.com/api/payment-webhook`
  - Header: `X-Webhook-Secret: <WEBHOOK_SECRET>` , `Content-Type: application/json`
  - Body: `{"text":"[notification_title] [notification_text]","method":"kpay"}` (Wave အတွက် `"wave"`)

## ၅။ Telegram Bot Webhook
Browser တွင် တစ်ကြိမ်ဖွင့်ပါ (token နေရာတွင် ကိုယ့် token ထည့်ပါ):
```
https://api.telegram.org/bot<TOKEN>/setWebhook?url=https://<service>.onrender.com/api/telegram-webhook
```
ဝယ်သူ ပြေစာတင်လျှင် Auto မကိုက်ပါက Owner ဆီ ပြေစာပုံ + [✅ Approve VIP] / [❌ Reject] ခလုတ်များ ရောက်လာမည်။

## ၆။ အသုံးပြုပုံ အကျဉ်း
- User: Username + Password (၆ လုံးအထက်) ဖြင့်သာ အကောင့်ဖောက်ရုံ။ အကောင့်တစ်ခုကို ဖုန်း ၁ လုံးတည်းသာ ဝင်နိုင်သည်။
- VIP 1 / VIP 2 သီးခြား Lock; ဈေးနှုန်း App ထဲ VIP Hub တွင်ကြည့်ပါ။ ငွေလွှဲပြေစာ Screenshot တင်ရုံဖြင့် Auto-Verify (Transaction ID ရိုက်စရာမလို)။
- Owner Panel: ဇာတ်ကား/အပိုင်းထည့်-ပြင်-ဖျက်၊ Episode Splitter၊ Settings၊ User VIP သက်တမ်း၊ Order Approve/Reject။ Series form တွင် **🖼 Thumbnail ပုံတင်ရန်** ခလုတ်၊ Episode row တိုင်းတွင် **📤 Video တင်ရန်** ခလုတ် ပါပြီး တင်ပြီးလျှင် Link အလိုအလျောက် ဖြည့်ပေးသည် (Link ကိုယ်တိုင်ထည့်ခြင်းလည်း ရသေးသည်)။
- Offline: Direct Link အပိုင်းများကို အပိုင်း ၂၀၀ အထိ ဒေါင်းပြီး PIN ဖြင့် သိမ်းကြည့်နိုင်။

## သတိပြုရန်
- လျှို့ဝှက်ကုဒ်အားလုံး Render Environment Variables တွင်သာ ထားပါ။ GitHub ပေါ် လုံးဝ မတင်ပါနှင့်။
- Telethon အပိုင်းခွဲစနစ်သည် ခွဲထားသော ဖိုင်များကို Free Storage မရှိသဖြင့် Server ပေါ်တွင်သာ ထားနိုင်သည် — Video Host သို့ ကိုယ်တိုင်တင်ပြီး Link များကို Owner Panel တွင် ပြန်ဖြည့်ရမည်။
