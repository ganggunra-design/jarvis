import { useEffect, useState } from 'react';
import {
  Check,
  Command,
  Copy,
  Cpu,
  Download,
  Globe,
  HardDrive,
  Keyboard,
  Mic,
  Monitor,
  ShieldCheck,
  Sparkles,
  Terminal,
  Volume2,
} from 'lucide-react';
import heroImg from './assets/images/minevoice_hero_1798030811361.jpg';
import logoImg from './assets/images/minevoice_logo_1798030810162.jpg';

type Lang = 'fa' | 'en';

interface CommandDemo {
  id: string;
  categoryFa: string;
  categoryEn: string;
  utteranceFa: string;
  utteranceEn: string;
  layerFa: string;
  layerEn: string;
  toolName: string;
  toolArgs: string;
  riskFa: string;
  riskEn: string;
  responseFa: string;
  responseEn: string;
}

const COMMAND_DEMOS: CommandDemo[] = [
  {
    id: 'install-vscode',
    categoryFa: 'نصب نرم‌افزار',
    categoryEn: 'Software Install',
    utteranceFa: '«از گوگل وی‌اس‌کد رو دانلود و نصب کن»',
    utteranceEn: '"Download and install VS Code from official sources"',
    layerFa: 'لایه ۱: ابزار اختصاصی winget و نصب‌کننده رسمی',
    layerEn: 'Layer 1: Dedicated winget & verified HTTPS installer',
    toolName: 'winget_install',
    toolArgs: '{"package_id": "Microsoft.VisualStudioCode", "silent": true}',
    riskFa: 'تأیید صوتی پیش از نصب',
    riskEn: 'Voice confirm before install',
    responseFa: '«نصب وی‌اس‌کد تمام شد؛ اکنون آماده‌ی بازکردن است.»',
    responseEn: '"Visual Studio Code installation completed and verified."',
  },
  {
    id: 'dark-mode',
    categoryFa: 'کنترل ویندوز',
    categoryEn: 'Windows Control',
    utteranceFa: '«تنظیمات ویندوز رو باز کن حالت تاریک رو روشن کن»',
    utteranceEn: '"Open Windows Settings and switch on Dark Mode"',
    layerFa: 'لایه ۲: ابزار اختصاصی UI Automation و دسترسی مستقیم عناصر',
    layerEn: 'Layer 2: Windows UI Automation tree & element click',
    toolName: 'uia_click_element',
    toolArgs: '{"window_title": "Settings", "name": "Personalization"}',
    riskFa: 'نوشتار ایمن تنظیمات',
    riskEn: 'Safe settings write',
    responseFa: '«حالت تاریک ویندوز روشن شد.»',
    responseEn: '"Windows Dark Mode has been enabled."',
  },
  {
    id: 'youtube-play',
    categoryFa: 'مرورگر زنده',
    categoryEn: 'Live Browser',
    utteranceFa: '«توی یوتیوب برو و اولین ویدئوی نتیجه‌ی جستجوی پایتون رو پخش کن»',
    utteranceEn: '"Go to YouTube and play the first video for Python"',
    layerFa: 'لایه ۱: مرورگر مداوم Playwright با پروفایل ماندگار کاربر',
    layerEn: 'Layer 1: Persistent Playwright Edge/Chrome browser session',
    toolName: 'browser_open -> browser_fill -> browser_click',
    toolArgs: '{"url": "https://www.youtube.com", "query": "Python tutorial"}',
    riskFa: 'کنترل استاندارد مرورگر',
    riskEn: 'Standard browser action',
    responseFa: '«پخش اولین ویدئوی آموزش پایتون آغاز شد.»',
    responseEn: '"Playing the top Python tutorial video in Edge."',
  },
  {
    id: 'reminder-fa',
    categoryFa: 'حافظه و یادآور',
    categoryEn: 'Memory & Reminders',
    utteranceFa: '«فردا ساعت ۹ یادم بنداز به پروژه سر بزنم»',
    utteranceEn: '"Remind me tomorrow at 9 AM to check the project"',
    layerFa: 'لایه ۱: تجزیه‌گر محاوره‌ای زمان فارسی + SQLite FTS5',
    layerEn: 'Layer 1: Conversational Persian time parser + SQLite FTS5',
    toolName: 'set_reminder',
    toolArgs: '{"title": "بررسی پروژه", "when_text": "فردا ساعت ۹"}',
    riskFa: 'ثبت خودکار محلی',
    riskEn: 'Automatic local write',
    responseFa: '«یادآور «بررسی پروژه» برای فردا ساعت ۰۹:۰۰ ثبت شد.»',
    responseEn: '"Reminder saved for tomorrow at 09:00."',
  },
  {
    id: 'vision-fallback',
    categoryFa: 'بینایی و کلیک دقیق',
    categoryEn: 'Vision Fallback',
    utteranceFa: '«یه اسکرین‌شات بگیر و بگو روی صفحه چیه»',
    utteranceEn: '"Take a screenshot and tell me what is on screen"',
    layerFa: 'لایه ۴: کپچر mss چندنمایشگره + تحلیل مدل بینایی',
    layerEn: 'Layer 4: Multi-monitor mss screen capture + Vision analysis',
    toolName: 'describe_screen',
    toolArgs: '{"question": "چه پنجره‌ای فعال است و پیام اصلی چیست؟"}',
    riskFa: 'فقط خواندن',
    riskEn: 'Read-only inspection',
    responseFa: '«پنجره‌ی ویرایشگر کد باز است و نتیجه‌ی تست‌ها سبز نمایش داده می‌شود.»',
    responseEn: '"Your editor is focused showing all 49 tests passing."',
  },
];

const ARCHITECTURE_LAYERS = [
  {
    icon: Mic,
    titleFa: 'شنیدن و گفتار فارسی آفلاین',
    titleEn: 'Offline Persian STT & Streaming TTS',
    descFa:
      'تشخیص گفتار سریع با faster-whisper (large-v3-turbo یا small)، تشخیص خودکار سکوت با webrtcvad و پاسخ صوتی جمله‌به‌جمله با piper-tts و قطع فوری هنگام صحبت کاربر.',
    descEn:
      'Local faster-whisper transcription with CPU int8 / CUDA float16 auto-selection, torch-free webrtcvad, and streaming fa_IR piper-tts with instant barge-in.',
  },
  {
    icon: Cpu,
    titleFa: 'عامل هوشمند چندمدله',
    titleEn: 'Provider-Agnostic Tool-Calling Agent',
    descFa:
      'سازگار با OpenAI، OpenRouter، Gemini و Ollama کاملاً محلی؛ نگه‌داری امن کلید API در Windows Credential Manager و سانسور خودکار از تمام لاگ‌ها.',
    descEn:
      'Works with OpenAI, OpenRouter, Gemini, LM Studio, and local Ollama. Keys stay in Windows Credential Manager and are redacted from rotating logs.',
  },
  {
    icon: Monitor,
    titleFa: 'سلسله‌مراتب ۴ لایه‌ی کنترل ویندوز',
    titleEn: '4-Layer Hands-Free Computer Control',
    descFa:
      'انتخاب هوشمندانه‌ی سریع‌ترین مسیر: ابزار اختصاصی، درخت عناصر UI Automation، میان‌برهای ویندوز، و اسکرین‌شات به همراه کلیک و تایپ یونیکد فارسی با حفظ کلیپ‌بورد.',
    descEn:
      'Prioritizes dedicated OS tools first, then UIA accessibility tree, keyboard shortcuts, and mss vision fallback with clipboard-preserving SendInput typing.',
  },
  {
    icon: ShieldCheck,
    titleFa: 'ایمنی سخت‌گیرانه و توقف فوری',
    titleEn: 'Defense-in-Depth Safety & Instant Cancel',
    descFa:
      'فهرست سیاه دائمی برای دستورات مخرب، تأیید صوتی یا پنجره‌ای برای کارهای حساس، و توقف اضطراری با کلید Esc یا گفتن «توقف»؛ هرگز رمز یا کپچا وارد نمی‌کند.',
    descEn:
      'Permanent destructive blacklist, voice/modal confirmation gates, Esc/spoken cancel, and strict refusal to bypass UAC, CAPTCHAs, or passwords.',
  },
];

const SHORTCUTS = [
  {
    keys: 'Ctrl + Space',
    descFa: 'شروع یا توقف گوش‌دادن فوری (فشار-و-صحبت)',
    descEn: 'Toggle push-to-talk voice capture anywhere in Windows',
  },
  {
    keys: 'Esc',
    descFa: 'توقف اضطراری صدای دستیار و لغو ابزار در حال اجرا',
    descEn: 'Instant barge-in mute and hard cancel of running tasks',
  },
  {
    keys: 'Ctrl + Shift + Space',
    descFa: 'نمایش پنجره و تمرکز مستقیم روی کادر تایپ متنی',
    descEn: 'Focus main RTL window and text prompt input',
  },
  {
    keys: 'Ctrl + Alt + Space',
    descFa: 'دیکته‌ی صوتی فارسی مستقیم درون برنامه‌ی فعال',
    descEn: 'Direct Persian voice dictation into active app cursor',
  },
];

const BUILD_COMMANDS = `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
uv sync --frozen
uv pip install openwakeword
uv run python scripts/fetch_assets.py --voices fa_IR-amir-medium
uv run pyinstaller packaging/MineVoice.spec --noconfirm
& "C:\\Program Files (x86)\\Inno Setup 6\\ISCC.exe" /DMyAppVersion=1.0.0 installer\\MineVoice.iss`;

const GITHUB_RELEASE_COMMANDS = `gh repo create minevoice --public --source=. --remote=origin --push
git tag v1.0.0
git push origin v1.0.0`;

export default function App() {
  const [lang, setLang] = useState<Lang>('fa');
  const [selectedDemoId, setSelectedDemoId] = useState<string>(COMMAND_DEMOS[0].id);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  useEffect(() => {
    document.documentElement.lang = lang;
    document.documentElement.dir = lang === 'fa' ? 'rtl' : 'ltr';
  }, [lang]);

  const activeDemo = COMMAND_DEMOS.find((item) => item.id === selectedDemoId) ?? COMMAND_DEMOS[0];

  const handleCopy = (key: string, value: string) => {
    navigator.clipboard?.writeText(value);
    setCopiedKey(key);
    window.setTimeout(() => setCopiedKey(null), 1800);
  };

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {/* Header: 3 clear zones (brand, single nav, language switch & build CTA) */}
      <header className="sticky top-0 z-30 border-b border-slate-200 bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-4 px-5 py-3.5">
          <a href="#top" className="flex items-center gap-3">
            <img
              src={logoImg}
              alt="MineVoice"
              className="h-9 w-9 rounded-lg border border-slate-200 object-cover"
            />
            <div>
              <div className="text-base font-bold tracking-tight text-slate-900">
                {lang === 'fa' ? 'ماین‌ویس | MineVoice' : 'MineVoice'}
              </div>
              <div className="text-xs text-slate-500">
                {lang === 'fa' ? 'دستیار صوتی فارسی ویندوز' : 'Persian Windows Voice Agent'}
              </div>
            </div>
          </a>

          <nav className="hidden items-center gap-6 text-sm font-medium text-slate-600 md:flex">
            <a href="#explorer" className="transition-colors hover:text-sky-700">
              {lang === 'fa' ? 'فرمان‌های صوتی' : 'Voice Commands'}
            </a>
            <a href="#architecture" className="transition-colors hover:text-sky-700">
              {lang === 'fa' ? 'معماری ۴ لایه' : 'Architecture'}
            </a>
            <a href="#shortcuts" className="transition-colors hover:text-sky-700">
              {lang === 'fa' ? 'میان‌برها' : 'Hotkeys'}
            </a>
            <a href="#install" className="transition-colors hover:text-sky-700">
              {lang === 'fa' ? 'ساخت و انتشار' : 'Build & Release'}
            </a>
          </nav>

          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={() => setLang((prev) => (prev === 'fa' ? 'en' : 'fa'))}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700 transition-colors hover:border-slate-300 hover:bg-slate-50"
            >
              <Globe className="h-3.5 w-3.5 text-sky-600" />
              <span>{lang === 'fa' ? 'EN' : 'فارسی'}</span>
            </button>
            <a
              href="#install"
              className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700"
            >
              <Download className="h-3.5 w-3.5" />
              <span>{lang === 'fa' ? 'دریافت و ساخت' : 'Get Windows EXE'}</span>
            </a>
          </div>
        </div>
      </header>

      <main id="top">
        {/* Hero Section */}
        <section className="border-b border-slate-200 bg-white">
          <div className="mx-auto grid max-w-6xl items-center gap-10 px-5 py-14 lg:grid-cols-12 lg:py-20">
            <div className="space-y-6 lg:col-span-6">
              <div className="inline-flex items-center gap-2 rounded border border-sky-200 bg-sky-50 px-2.5 py-1 text-xs font-semibold text-sky-800">
                <Sparkles className="h-3.5 w-3.5" />
                <span>
                  {lang === 'fa'
                    ? 'نسخه ۱.۰.۰ — اختصاصی ویندوز ۱۰ و ۱۱ (x64)'
                    : 'v1.0.0 — Native Windows 10 & 11 (x64)'}
                </span>
              </div>

              <h1 className="text-3xl leading-tight font-extrabold tracking-tight text-slate-950 sm:text-4xl lg:text-[2.6rem]">
                {lang === 'fa'
                  ? 'فقط به فارسی حرف بزنید؛ کامپیوتر خودش انجام می‌دهد.'
                  : 'Speak naturally in Persian; your Windows PC acts autonomously.'}
              </h1>

              <p className="max-w-xl text-base leading-relaxed text-slate-600 sm:text-lg">
                {lang === 'fa'
                  ? 'ماین‌ویس یک دستیار صوتی رومیزی راست‌به‌چپ با تشخیص گفتار محلی، صدای طبیعی فارسی و عامل کنترل کامل ویندوز است که کارهای روزمره را بدون لمس موس و کیبورد به سرانجام می‌رساند.'
                  : 'MineVoice pairs offline faster-whisper Persian transcription and streaming Piper fa_IR speech with a 60+ tool agent loop across UI Automation, Playwright, and Vision.'}
              </p>

              <div className="flex flex-wrap items-center gap-3 pt-1">
                <a
                  href="#install"
                  className="inline-flex items-center gap-2 rounded-lg bg-sky-600 px-5 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-sky-700"
                >
                  <Download className="h-4 w-4" />
                  <span>
                    {lang === 'fa' ? 'راهنمای ساخت نصاب ویندوز' : 'Build & Installer Guide'}
                  </span>
                </a>
                <a
                  href="#explorer"
                  className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-5 py-2.5 text-sm font-semibold text-slate-800 transition-colors hover:bg-slate-50"
                >
                  <Mic className="h-4 w-4 text-sky-600" />
                  <span>{lang === 'fa' ? 'آزمایش جریان فرمان‌ها' : 'Explore Command Flow'}</span>
                </a>
              </div>

              <dl className="grid grid-cols-3 gap-4 border-t border-slate-200 pt-6">
                <div>
                  <dt className="text-xs font-medium text-slate-500">
                    {lang === 'fa' ? 'ابزارهای یکپارچه' : 'Built-in Tools'}
                  </dt>
                  <dd dir="ltr" className="mt-1 inline-block text-xl font-bold text-slate-900">
                    68+
                  </dd>
                </div>
                <div>
                  <dt className="text-xs font-medium text-slate-500">
                    {lang === 'fa' ? 'تست‌های خودکار' : 'Automated Suite'}
                  </dt>
                  <dd dir="ltr" className="mt-1 inline-block text-xl font-bold text-slate-900">
                    53
                  </dd>
                </div>
                <div>
                  <dt className="text-xs font-medium text-slate-500">
                    {lang === 'fa' ? 'حالت آفلاین کامل' : '100% Local Option'}
                  </dt>
                  <dd dir="ltr" className="mt-1 inline-block text-xl font-bold text-slate-900">
                    Ollama + Piper
                  </dd>
                </div>
              </dl>
            </div>

            <div className="lg:col-span-6">
              <div className="overflow-hidden rounded-xl border border-slate-200 bg-slate-100 shadow-sm">
                <img
                  src={heroImg}
                  alt={
                    lang === 'fa'
                      ? 'پیش‌نمایش پنجره‌ی دستیار فارسی ماین‌ویس روی دسکتاپ ویندوز'
                      : 'MineVoice desktop assistant floating orb and RTL bubble showcase'
                  }
                  className="aspect-video w-full object-cover"
                />
              </div>
            </div>
          </div>
        </section>

        {/* Interactive Voice Command Explorer */}
        <section id="explorer" className="mx-auto max-w-6xl px-5 py-14">
          <div className="mb-8 flex flex-col justify-between gap-4 border-b border-slate-200 pb-5 sm:flex-row sm:items-end">
            <div>
              <h2 className="text-2xl font-bold tracking-tight text-slate-950">
                {lang === 'fa'
                  ? 'چگونه یک جمله‌ی فارسی به اقدام واقعی تبدیل می‌شود'
                  : 'How a Spoken Persian Command Executes End-to-End'}
              </h2>
              <p className="mt-1 text-sm text-slate-600">
                {lang === 'fa'
                  ? 'یکی از فرمان‌های واقعی پذیرش ویندوز را انتخاب کنید تا مسیر ابزار، ایمنی و پاسخ صوتی را ببینید.'
                  : 'Inspect the normalization, layer routing, safety gate, and synthesized reply for real acceptance scenarios.'}
              </p>
            </div>
          </div>

          <div className="grid gap-6 lg:grid-cols-12">
            <div className="space-y-2 lg:col-span-5">
              {COMMAND_DEMOS.map((demo) => {
                const isSelected = demo.id === activeDemo.id;
                return (
                  <button
                    key={demo.id}
                    type="button"
                    onClick={() => setSelectedDemoId(demo.id)}
                    className={`w-full rounded-lg border p-4 text-start transition-colors ${
                      isSelected
                        ? 'border-sky-600 bg-white shadow-xs'
                        : 'border-slate-200 bg-white/70 hover:border-slate-300 hover:bg-white'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-sky-700">
                        {lang === 'fa' ? demo.categoryFa : demo.categoryEn}
                      </span>
                      <span className="text-[11px] font-medium text-slate-500">
                        {lang === 'fa' ? demo.riskFa : demo.riskEn}
                      </span>
                    </div>
                    <div className="mt-1.5 text-sm font-semibold text-slate-900">
                      {lang === 'fa' ? demo.utteranceFa : demo.utteranceEn}
                    </div>
                  </button>
                );
              })}
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-6 lg:col-span-7">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-4">
                <div className="flex items-center gap-2 text-xs font-semibold text-sky-700">
                  <Command className="h-4 w-4" />
                  <span>{lang === 'fa' ? activeDemo.layerFa : activeDemo.layerEn}</span>
                </div>
                <div className="rounded border border-slate-200 bg-slate-50 px-2 py-0.5 text-xs font-medium text-slate-700">
                  {lang === 'fa' ? activeDemo.riskFa : activeDemo.riskEn}
                </div>
              </div>

              <div className="mt-5 space-y-5">
                <div>
                  <div className="text-xs font-semibold text-slate-500">
                    {lang === 'fa' ? '۱. ورودی صوتی کاربر' : '1. User Spoken Input'}
                  </div>
                  <div className="mt-1.5 rounded-lg border border-slate-200 bg-slate-50 p-3.5 text-base font-medium text-slate-900">
                    {lang === 'fa' ? activeDemo.utteranceFa : activeDemo.utteranceEn}
                  </div>
                </div>

                <div>
                  <div className="text-xs font-semibold text-slate-500">
                    {lang === 'fa'
                      ? '۲. فراخوانی ابزار از AgentLoop'
                      : '2. Tool Dispatched by AgentLoop'}
                  </div>
                  <div
                    dir="ltr"
                    className="mt-1.5 overflow-x-auto rounded-lg border border-slate-800 bg-slate-950 p-4 text-left text-xs text-slate-100"
                  >
                    <div className="font-semibold text-sky-400">{activeDemo.toolName}</div>
                    <pre className="mt-1.5 text-slate-300">{activeDemo.toolArgs}</pre>
                  </div>
                </div>

                <div>
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-500">
                    <Volume2 className="h-3.5 w-3.5 text-sky-600" />
                    <span>
                      {lang === 'fa'
                        ? '۳. پاسخ صوتی فارسی (Piper TTS)'
                        : '3. Synthesized Reply (Piper fa_IR)'}
                    </span>
                  </div>
                  <div className="mt-1.5 rounded-lg border border-sky-200 bg-sky-50/70 p-3.5 text-sm font-medium text-slate-900">
                    {lang === 'fa' ? activeDemo.responseFa : activeDemo.responseEn}
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Architecture Grid */}
        <section id="architecture" className="border-y border-slate-200 bg-white">
          <div className="mx-auto max-w-6xl px-5 py-14">
            <div className="mb-8 max-w-2xl">
              <h2 className="text-2xl font-bold tracking-tight text-slate-950">
                {lang === 'fa'
                  ? 'مهندسی ماژولار برای اجرای مطمئن در ویندوز'
                  : 'Engineered for Reliable Windows Desktop Execution'}
              </h2>
              <p className="mt-1.5 text-sm text-slate-600">
                {lang === 'fa'
                  ? 'هر زیرسیستم برای تاخیر کم، ایمنی کاربر و کارکرد بدون وابستگی به پایتون در سیستم مقصد طراحی شده است.'
                  : 'Every subsystem is isolated for low latency, user safety, and single-click standalone Windows installation.'}
              </p>
            </div>

            <div className="grid gap-5 md:grid-cols-2">
              {ARCHITECTURE_LAYERS.map((item) => {
                const Icon = item.icon;
                return (
                  <div
                    key={item.titleEn}
                    className="rounded-xl border border-slate-200 bg-slate-50/60 p-6"
                  >
                    <div className="flex items-center gap-3">
                      <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-sky-200 bg-sky-50 text-sky-700">
                        <Icon className="h-4.5 w-4.5" />
                      </div>
                      <h3 className="text-base font-bold text-slate-900">
                        {lang === 'fa' ? item.titleFa : item.titleEn}
                      </h3>
                    </div>
                    <p className="mt-3 text-sm leading-relaxed text-slate-600">
                      {lang === 'fa' ? item.descFa : item.descEn}
                    </p>
                  </div>
                );
              })}
            </div>
          </div>
        </section>

        {/* Hotkeys */}
        <section id="shortcuts" className="mx-auto max-w-6xl px-5 py-14">
          <div className="mb-6 flex items-center gap-2.5">
            <Keyboard className="h-5 w-5 text-sky-600" />
            <h2 className="text-2xl font-bold tracking-tight text-slate-950">
              {lang === 'fa' ? 'میان‌برهای سراسری ویندوز' : 'Global Windows Hotkeys'}
            </h2>
          </div>

          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {SHORTCUTS.map((sc) => (
              <div
                key={sc.keys}
                className="rounded-xl border border-slate-200 bg-white p-5"
              >
                <div
                  dir="ltr"
                  className="inline-block rounded border border-slate-300 bg-slate-100 px-2.5 py-1 font-mono text-xs font-semibold text-slate-900"
                >
                  {sc.keys}
                </div>
                <p className="mt-3 text-sm leading-relaxed text-slate-600">
                  {lang === 'fa' ? sc.descFa : sc.descEn}
                </p>
              </div>
            ))}
          </div>
        </section>

        {/* Build & Release Guide */}
        <section id="install" className="border-t border-slate-200 bg-white">
          <div className="mx-auto max-w-6xl px-5 py-14">
            <div className="grid gap-8 lg:grid-cols-12">
              <div className="space-y-4 lg:col-span-5">
                <div className="flex items-center gap-2 text-sm font-semibold text-sky-700">
                  <HardDrive className="h-4 w-4" />
                  <span>PyInstaller + Inno Setup 6</span>
                </div>
                <h2 className="text-2xl font-bold tracking-tight text-slate-950">
                  {lang === 'fa'
                    ? 'ساخت نصاب ویندوز و انتشار خودکار گیت‌هاب'
                    : 'Build the Windows Setup EXE & Trigger Release CI'}
                </h2>
                <p className="text-sm leading-relaxed text-slate-600">
                  {lang === 'fa'
                    ? 'فایل‌های MineVoice.spec، MineVoice.iss و گردش‌کارهای GitHub Actions (ci.yml و release.yml) آماده هستند. با تگ v1.0.0 فایل MineVoice-Setup-1.0.0.exe به‌صورت خودکار ساخته و منتشر می‌شود.'
                    : 'The repository ships MineVoice.spec, MineVoice.iss, and GitHub Actions workflows. Pushing any v* tag builds and attaches MineVoice-Setup-x.y.z.exe to Releases.'}
                </p>

                <div className="rounded-xl border border-amber-200 bg-amber-50/70 p-4 text-xs leading-relaxed text-amber-950">
                  <strong className="font-semibold">
                    {lang === 'fa' ? 'یادداشت Windows SmartScreen:' : 'Windows SmartScreen Note:'}
                  </strong>{' '}
                  {lang === 'fa'
                    ? 'نصاب منبع‌باز بدون گواهی امضای کد تجاری منتشر می‌شود؛ در صورت نمایش هشدار ویندوز، روی More info و سپس Run anyway بزنید.'
                    : 'Unsigned open-source installers trigger SmartScreen on first run. Click More info -> Run anyway after verifying the GitHub Release checksum.'}
                </div>
              </div>

              <div className="space-y-4 lg:col-span-7">
                <div className="rounded-xl border border-slate-200 bg-slate-950 p-4 text-slate-100">
                  <div className="mb-2.5 flex items-center justify-between gap-2 border-b border-slate-800 pb-2.5">
                    <span className="flex items-center gap-2 text-xs font-medium text-slate-300">
                      <Terminal className="h-3.5 w-3.5 text-sky-400" />
                      <span>Windows PowerShell — Build Installer</span>
                    </span>
                    <button
                      type="button"
                      onClick={() => handleCopy('build', BUILD_COMMANDS)}
                      className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800"
                    >
                      {copiedKey === 'build' ? (
                        <Check className="h-3.5 w-3.5 text-emerald-400" />
                      ) : (
                        <Copy className="h-3.5 w-3.5" />
                      )}
                      <span>{copiedKey === 'build' ? 'Copied' : 'Copy'}</span>
                    </button>
                  </div>
                  <pre
                    dir="ltr"
                    className="overflow-x-auto whitespace-pre-wrap break-all text-left text-xs leading-relaxed"
                  >
                    {BUILD_COMMANDS}
                  </pre>
                </div>

                <div className="rounded-xl border border-slate-200 bg-slate-950 p-4 text-slate-100">
                  <div className="mb-2.5 flex items-center justify-between gap-2 border-b border-slate-800 pb-2.5">
                    <span className="flex items-center gap-2 text-xs font-medium text-slate-300">
                      <Terminal className="h-3.5 w-3.5 text-sky-400" />
                      <span>GitHub Release Trigger (Tag Push)</span>
                    </span>
                    <button
                      type="button"
                      onClick={() => handleCopy('release', GITHUB_RELEASE_COMMANDS)}
                      className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800"
                    >
                      {copiedKey === 'release' ? (
                        <Check className="h-3.5 w-3.5 text-emerald-400" />
                      ) : (
                        <Copy className="h-3.5 w-3.5" />
                      )}
                      <span>{copiedKey === 'release' ? 'Copied' : 'Copy'}</span>
                    </button>
                  </div>
                  <pre dir="ltr" className="overflow-x-auto text-left text-xs leading-relaxed">
                    {GITHUB_RELEASE_COMMANDS}
                  </pre>
                </div>
              </div>
            </div>
          </div>
        </section>
      </main>

      <footer className="border-t border-slate-200 bg-slate-50">
        <div className="mx-auto flex max-w-6xl flex-col items-start justify-between gap-3 px-5 py-6 text-xs text-slate-500 sm:flex-row sm:items-center">
          <div>
            {lang === 'fa'
              ? 'ماین‌ویس — دستیار صوتی فارسی ویندوز ۱۰/۱۱ تحت مجوز MIT'
              : 'MineVoice — Open-source Persian Windows desktop assistant under the MIT License'}
          </div>
          <div className="flex items-center gap-5">
            <span>Python 3.12 · PySide6 · faster-whisper · Piper TTS</span>
          </div>
        </div>
      </footer>
    </div>
  );
}
