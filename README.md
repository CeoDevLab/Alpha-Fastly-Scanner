# ⚡ Alpha Fastly Edge Scanner (`VLESS + XHTTP + TLS + Port 443`)

<div align="center">

**اسکنر حرفه‌ای و دو‌فازی آی‌پی تمیز Fastly — مخصوص کانفیگ‌های `VLESS + XHTTP + TLS (Port 443)`**  
**Two-Phase Clean IP Scanner for Fastly CDN — Built specifically for `VLESS + XHTTP + TLS (Port 443)`**

![Platform](https://img.shields.io/badge/Platform-Windows%20x64%20%7C%20Ubuntu%20%2F%20Linux%20x64-00E5FF?style=for-the-badge)
![Protocol](https://img.shields.io/badge/Protocol-VLESS%20%2B%20XHTTP%20%2B%20TLS%20%3A443-00FF9C?style=for-the-badge)
![Xray](https://img.shields.io/badge/Embedded%20Core-Xray%2026%2B-B388FF?style=for-the-badge)
![License](https://img.shields.io/badge/License-MIT-FFD166?style=for-the-badge)

</div>

---

## ⚠️ نکته مهم / Important Notice

- این ابزار و آموزش **مخصوص کانفیگ‌های `VLESS + XHTTP + TLS` روی پورت `443` (پشت CDN فستلی / Fastly)** طراحی شده است.
- هسته **Xray 26+** به صورت داخلی داخل فایل اجرایی باندل شده؛ بنابراین **نیازی به نصب Python یا دانلود جداگانه Xray ندارید** (پشتیبانی کامل از `pcs` / `vcn` / `xhttp` / `h2`).
- تمام نتایج از **اولین پینگ سالم** به‌صورت لحظه‌ای ذخیره می‌شوند (حتی اگر وسط اسکن `Esc` بزنید یا پنجره را ببندید).

> **Note (EN):** This scanner is built specifically for **VLESS + XHTTP + TLS on Port 443** behind **Fastly CDN**. It ships with an embedded **Xray 26+** core (`pcs` / `vcn` / `xhttp` ready) — no Python installation required on Windows or Ubuntu/Linux.

---

## ✨ ویژگی‌ها / Features

- **دو فازی واقعی (Two-Phase Engine):**
  - **فاز ۱ (Real Xray Config Ping):** پینگ واقعی با هسته Xray به صورت موازی روی رنج‌های تصادفی Fastly یا فایل دلخواه `ips.txt`.
  - **فاز ۲ (Sequential 1-by-1 Speed Test):** تست سرعت دانلود (و آپلود اختیاری) به صورت **تک‌تک** با نمونه اختصاصی Xray برای دقت واقعی (با فیلتر حداقل سرعت `Min Speed`).
- **تنظیم SNI دلخواه:** پیش‌فرض روی `cdn.akamai.steamstatic.com` با امکان وارد کردن هر SNI دلخواه.
- **ذخیره لحظه‌ای (Live Auto-Save):** از همان اولین آی‌پی سالم، دو فایل کنار برنامه ساخته و لحظه‌ای آپدیت می‌شوند:
  - `FastlyResult-YYYYMMDD-HHMMSS.txt` — گزارش کامل و جدولی هر دو فاز
  - `FastlyLinks-YYYYMMDD-HHMMSS.txt` و `fastly_results.txt` — لینک‌های آماده VLESS مرتب‌شده از بیشترین سرعت
- **کنترل کامل با کیبورد:**
  - `↑ / ↓` جابه‌جایی بین گزینه‌ها
  - `← / →` تغییر مقدار
  - `Space` ویرایش / پیست کردن کانفیگ یا SNI / روشن و خاموش کردن
  - `Enter` تایید و مرحله بعد
  - `Esc` بازگشت به مرحله قبل یا لغو تمیز اسکن در هر لحظه (با ذخیره نتایج تا همان لحظه)
- **اسکن همسایه‌ها (Neighbors):** قابلیت اسکن خودکار آی‌پی‌های مجاور (`±2`) اطراف هر آی‌پی سالم.

---

## 📥 دانلود نسخه آماده / Download Prebuilt Binaries

فایل آماده سیستم‌عامل خود را از بخش **[Releases](../../releases/latest)** دانلود کنید:

| سیستم‌عامل (OS) | معماری | نام فایل | نیازمندی |
|---|---|---|---|
| **Windows 10 / 11** | `amd64` (`x86_64`) | `AlphaFastlyScanner-windows-amd64.exe` | بدون نیاز به نصب هیچ برنامه‌ای (مستقیم دابل‌کلیک کنید) |
| **Ubuntu / Debian / Linux** | `amd64` (`x86_64`) | `AlphaFastlyScanner-linux-amd64` | فقط `curl` روی سیستم نصب باشد |
| **سایر سیستم‌ها (macOS / ARM)** | Universal | `alpha_fastly_scanner.py` | Python 3.9+ و `xray` در کنار فایل |

---

## 🚀 راهنمای استفاده / Quick Start

### 1️⃣ روی ویندوز (Windows amd64)
1. فایل `AlphaFastlyScanner-windows-amd64.exe` (و در صورت تمایل `ips.txt`) را از بخش **Releases** دانلود کنید.
2. قبل از اسکن، **VPN و حالت TUN (`Enable Tun`)** را خاموش کنید تا سرعت واقعی اینترنتتان اندازه‌گیری شود.
3. روی `AlphaFastlyScanner-windows-amd64.exe` دابل‌کلیک کنید.
4. در **مرحله ۱ (`Target & SNI`)**: منبع آی‌پی (`Random` یا `From File`)، `SNI` (پیش‌فرض `cdn.akamai.steamstatic.com` یا دلخواه)، تعداد آی‌پی و Workers را انتخاب کنید و `Enter` بزنید.
5. در **مرحله ۲ (`Config & Speed`)**: روی `VLESS Link` کلید `Space` یا `Enter` بزنید و لینک **`vless://...` (`XHTTP + TLS + 443`)** خودتان را پیست کنید، حداقل سرعت و حجم تست را انتخاب کنید و `Enter` بزنید.

### 2️⃣ روی اوبونتو و لینوکس (Ubuntu / Linux amd64)
```bash
# دانلود آخرین نسخه لینوکس از Releases
chmod +x AlphaFastlyScanner-linux-amd64
./AlphaFastlyScanner-linux-amd64
```
*(اگر `curl` روی سرور/لینوکس نصب نیست: `sudo apt update && sudo apt install -y curl`)*

### 3️⃣ استفاده از رنج دلخواه (`ips.txt`)
کافی است یک فایل `ips.txt` کنار فایل اجرایی بسازید و هر رنج CIDR یا آی‌پی را در یک خط قرار دهید، سپس در مرحله ۱ گزینه **`From File (ips.txt)`** را انتخاب کنید:
```text
90.98.22.0/24
90.98.23.0/24
146.75.57.0/24
146.75.58.0/24
151.101.70.0/24
```

---

## 🛠️ ساختار کانفیگ پشتیبانی‌شده (`VLESS + XHTTP + TLS + 443`)

نمونه ساختار لینک ورودی:
```text
vless://<UUID>@<ADDRESS>:443?encryption=none&type=xhttp&security=tls&sni=cdn.akamai.steamstatic.com&pcs=<CERT_SHA256>&alpn=h2&fp=firefox&host=<YOUR_FASTLY_SUBDOMAIN>.global.ssl.fastly.net&path=/assets&mode=auto#MyFastly
```

- پشتیبانی کامل از `pcs` (`pinnedPeerCertSha256`) و `vcn` (`verifyPeerCertByName`)
- پشتیبانی کامل از `alpn=h2` و `alpn=http/1.1`
- پشتیبانی کامل از `mode=auto` و `mode=packet-up`

---

## 📄 License

Released under the **MIT License**.
