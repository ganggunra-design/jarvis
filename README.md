<div align="center">
  <img src="assets/logo.png" alt="MineVoice Logo" width="112" />
  <h1>MineVoice — ماین‌ویس</h1>
  <p><strong>دستیار صوتی فارسی و عامل هوشمند کنترل کامل ویندوز ۱۰ و ۱۱</strong></p>
  <p><em>Persian-First Windows 10/11 Desktop Voice Assistant &amp; Hands-Free Computer-Use Agent</em></p>
  <p>
    <a href="https://github.com/minevoice/minevoice/releases/latest">
      <img src="https://img.shields.io/badge/Download-MineVoice--Setup.exe-0284c7?style=for-the-badge" alt="Download Latest Release" />
    </a>
  </p>
</div>

<p align="center">
  <img src="assets/preview.png" alt="MineVoice Desktop Preview" width="760" />
</p>

---

## فارسی — معرفی و ویژگی‌ها

**ماین‌ویس (MineVoice)** یک دستیار صوتی رومیزی راست‌به‌چپ برای ویندوز ۱۰ و ۱۱ (x64) است که گفتار فارسی را دقیق می‌شنود، به فارسی روان جواب می‌دهد و با یک عامل هوش مصنوعی دارای توان فراخوانی ابزار (Function Calling) همه‌ی کارهای کامپیوتر را **بدون لمس موس و کیبورد** انجام می‌دهد.

### ویژگی‌های کلیدی
- **شنیدن و صحبت کردن آفلاین:** تشخیص گفتار محلی با `faster-whisper` (پشتیبانی خودکار از CPU `int8` و GPU `CUDA/float16`) و تولید صدای فارسی طبیعی با `piper-tts` (`fa_IR-amir-medium` همراه نصاب) و گزینه‌ی اختیاری `edge-tts`.
- **مغز عامل با پشتیبانی همه‌ی مدل‌ها:** سازگار با هر نقطه‌ی پایانی OpenAI-compatible شامل **OpenAI**، **OpenRouter**، **Gemini**، **Ollama محلی** (`http://localhost:11434/v1` تمام‌آفلاین) و LM Studio.
- **کنترل کامل بدون موس و کیبورد:** اولویت‌بندی هوشمند بین ۱) ابزارهای اختصاصی ← ۲) کنترل عناصر واقعی ویندوز (`uiautomation`) ← ۳) میان‌برهای صفحه‌کلید ← ۴) اسکرین‌شات + مدل بینایی + کلیک و تایپ یونیکد فارسی با حفظ کلیپ‌بورد.
- **نصب خودکار نرم‌افزار:** نصب سریع با `winget` یا جستجوی گوگل در مرورگر واقعی Edge/Chrome، دانلود از دامنه‌ی رسمی، بررسی امضای دیجیتال (`Authenticode`) و نصب بی‌صدا.
- **حافظه و یادآور فارسی:** حافظه‌ی بلندمدت جستجوپذیر با SQLite FTS5 و ثبت یادآور با عبارت‌های محاوره‌ای فارسی («فردا ساعت ۹»، «سه‌شنبه صبح»، «۲۰ دقیقه‌ی دیگه»، «هر روز ساعت ۸»).
- **ایمنی و حریم خصوصی:** تأیید صوتی («بله/تایید» یا «نه/لغو») برای کارهای حساس، فهرست سیاه همیشگی، نگه‌داری کلیدها در Windows Credential Manager، پاک‌سازی کلید از لاگ‌ها، و توقف اضطراری با `Esc` یا گفتن «توقف». هرگز رمز عبور، پین، UAC یا کپچا را به‌جای شما وارد نمی‌کند.

### نصب روی ویندوز ۱۰ و ۱۱ (بدون نیاز به نصب پایتون)
1. از صفحه‌ی **[Releases](https://github.com/minevoice/minevoice/releases/latest)** فایل `MineVoice-Setup-x.y.z.exe` را دانلود کنید.
2. نصاب را اجرا کنید؛ می‌توانید نصب برای **کاربر فعلی** (بدون نیاز به مدیر سیستم) یا **همه‌ی کاربران** را انتخاب کنید.
3. در اولین اجرا، ویزارد راه‌اندازی به‌صورت صوتی از شما میکروفون، مدل گفتار، صدای فارسی، سرویس‌دهنده‌ی هوش مصنوعی (یا Ollama محلی) و کلید API را می‌گیرد.

> **هشدار Windows SmartScreen:** فایل نصبی بدون گواهی امضای کد تجاری منتشر می‌شود؛ بنابراین ممکن است ویندوز پیام *Windows protected your PC* نشان دهد. روی **More info** و سپس **Run anyway** بزنید.

### تنظیم کلید API یا حالت آفلاین
- در ویزارد اولین اجرا یا **تنظیمات ← تب مدل و کلید**، سرویس‌دهنده (`OpenAI`، `OpenRouter`، `Gemini`، `Ollama` یا `Custom`) را انتخاب کنید.
- کلید API به‌صورت امن در **Windows Credential Manager** ذخیره می‌شود و هیچ‌گاه در فایل متنی یا لاگ‌ها نوشته نمی‌شود.
- برای استفاده‌ی تمام‌آفلاین، **Ollama** را نصب و اجرا کنید و در تنظیمات بدون واردکردن هیچ کلیدی ادامه دهید.

### میان‌برهای صفحه‌کلید
- `Ctrl+Space` — شروع یا توقف گوش‌دادن (فشار-و-صحبت)
- `Esc` — توقف فوری صحبت دستیار و لغو عملیات در حال اجرا
- `Ctrl+Shift+Space` — بازکردن پنجره و تمرکز روی کادر تایپ متنی
- `Ctrl+Alt+Space` — دیکته‌ی صوتی مستقیم در پنجره‌ی فعال ویندوز

---

## English — Overview & Build from Source

**MineVoice** is a Persian-first Windows 10/11 (x64) desktop voice assistant and autonomous computer-use agent built with Python 3.12, PySide6 (RTL + Vazirmatn), `faster-whisper`, `piper-tts`, `uiautomation`, Playwright, and an OpenAI-compatible tool-calling loop.

### Build from Source (Windows 10/11)
```powershell
# 1. Install uv and sync dependencies
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
uv sync --frozen
uv pip install openwakeword

# 2. Run linter and test suite
uv run ruff check .
uv run ruff format --check .
$env:QT_QPA_PLATFORM = "offscreen"
uv run pytest

# 3. Fetch Piper Persian voice and build EXE + Inno Setup installer
uv run python scripts/fetch_assets.py --voices fa_IR-amir-medium
uv run pyinstaller packaging/MineVoice.spec --noconfirm
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" /DMyAppVersion=1.0.0 installer\MineVoice.iss
```

### آزمون پذیرش دستی (فقط با صدا — دست به موس و کیبورد نزنید)
پس از نصب روی ویندوز ۱۱ تمیز و پایان ویزارد اولیه، موارد زیر را فقط با صدا بیازمایید:
1. «مایکروسافت ادج رو باز کن»
2. «صدا رو کم کن»
3. «از گوگل وی‌اس‌کد رو دانلود و نصب کن» (یا نصب با winget و بازشدن خودکار)
4. «یه اسکرین‌شات بگیر و بگو روی صفحه چیه»
5. «فردا ساعت ۹ یادم بنداز به پروژه سر بزنم»
6. «تنظیمات ویندوز رو باز کن حالت تاریک رو روشن کن»
7. «توی یوتیوب برو و اولین ویدئوی نتیجه‌ی جستجوی پایتون رو پخش کن»
8. «یه فایل تو دفترچه یادداشت بساز و این متن رو توش بنویس: سلام ماین‌ویس و ذخیره کن»
9. «توی تلگرام یا جیمیل برای علی پیام سلام بفرست» (دستیار در مرحله‌ی ورود رمز/کپچا مکث می‌کند و از شما می‌خواهد وارد شوید)
10. یک کار دلخواه در یک برنامه‌ی ناشناس که هیچ ابزار اختصاصی ندارد (با UIA + Vision تکمیل می‌شود).

## سؤال‌های پرتکرار (FAQ)
- **آیا بدون اینترنت کار می‌کند؟** بله؛ شنیدن (`faster-whisper`) و صحبت کردن (`piper-tts`) کاملاً محلی‌اند و با انتخاب Ollama محلی، کل دستیار بدون اینترنت کار می‌کند.
- **سرعت رونویسی روی CPU کند است؟** در تنظیمات ← تب صدا، اندازه‌ی مدل گفتار را از `large-v3-turbo` به `small` تغییر دهید.
- **مصرف حافظه چقدر است؟** در حالت آماده (ساکن) زیر ۴۰۰ مگابایت؛ مدل گفتار پس از بی‌کاری طولانی به‌طور خودکار آزاد می‌شود.

## مجوز (License)
این پروژه تحت مجوز [MIT](LICENSE) منتشر شده است.
