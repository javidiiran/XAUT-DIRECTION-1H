# DIRECTION — موتور ۲: موتور پژوهشی چندخانواده‌ای

## جایگاه در معماری چندموتوره
این پیاده‌سازی رسماً **Motor 2 (motor_02)** است. موتورهای DIRECTION مستقل‌اند: هر موتور منطق، ویژگی‌ها، آموزش، اعتبارسنجی، معیارها و گزارش خروجی خودش را دارد. هیچ موتور برای تولید نتیجه به خروجی موتور دیگر وابسته نیست.
- موتور ۱: موتور مستقل اول؛ در این تغییر دست‌نخورده می‌ماند.
- موتور ۲: موتور پژوهشی چندخانواده‌ای حاضر.
- موتورهای بعدی: شناسهٔ مستقل مانند motor_03 و گزارش مستقل.
- انتخاب نهایی فقط پس از مقایسهٔ خارج از نمونهٔ هم‌دوره و هم‌شرایط انجام می‌شود.

## دامنه
فقط BTC Futures با نماد Kraken Futures `PF_XBTUSD`. ویژگی‌ها روی کندل‌های بسته‌شدهٔ یک‌ساعته و تاریخچهٔ گذشته محاسبه می‌شوند. timestamp ویژگی به زمان بسته‌شدن کندل اشاره دارد؛ داده‌های معاملات، Funding، OI و IV فقط با as-of تا همان لحظه مجازند. افق‌های هدف ۶، ۱۲ و ۲۴ ساعت‌اند و برای هر افق مدل و ارزیابی جداگانه وجود دارد.

## خانواده‌های شاخص فعلی
1. **Order flow:** VPIN با باکت‌های حجم برابر، CVD، عدم‌تعادل خرید/فروش و نسبت حجم خرید به فروش. همهٔ این ویژگی‌ها به معاملات دارای timestamp و سمت تهاجمی واقعی نیاز دارند؛ VPIN علاوه بر آن به اندازهٔ باکت نیاز دارد. حجم کندل هرگز جایگزین سمت معاملات نمی‌شود.
2. **Price jump:** z-score جهش، تعداد و شدت/خوشه‌بندی، اندازه و جهت جهش، نسبت واریانس تحقق‌یافته به مؤلفهٔ bipower variation. این نسخه یک غربال trailing است و هنوز پیاده‌سازی کامل Lee–Mykland یا آزمون Jiang–Oomen محسوب نمی‌شود.
3. **Time-series momentum:** بازده‌های ۱، ۳، ۶، ۱۲، ۲۴ و ۴۸ ساعت، بازده تعدیل‌شده با نوسان، شیب لگاریتم قیمت، efficiency ratio و سهم کندل‌های مثبت.
4. **Volatility:** realized volatility در ۶/۲۴/۷۲ ساعت، نسبت رژیم کوتاه‌مدت به بلندمدت، دامنه، downside/upside volatility و bipower variation. VIX و BTC implied volatility فقط ورودی خارجی‌اند؛ VIX جانشین IV بیت‌کوین نیست.
5. **Trend/structure:** فاصلهٔ EMAها، RSI، هیستوگرام MACD نرمال‌شده با ATR، +DI/-DI، ADX، ATR درصدی و جایگاه قیمت در دامنهٔ ۲۴ساعته.
6. **Volume flow:** حجم نسبی و z-score حجم، شیب OBV، CMF، MFI و فاصله از VWAP محاسبه‌شده از کندل‌ها. این‌ها proxy مبتنی بر OHLCV هستند و جایگزین جریان سفارش با سمت تهاجمی واقعی نیستند.
7. **Mean reversion/range:** z-score و پهنای Bollinger و Stochastic K/D برای تشخیص کشیدگی/بازگشت به میانگین.
8. **Futures context:** نرخ Funding، تغییرات Funding، تغییرات Open Interest، واگرایی OI و قیمت، و basis. این سری‌ها باید از تاریخچهٔ timestampدار وارد شوند؛ مقدار فعلی ticker نباید به گذشته نسبت داده شود.

## دریافت داده و ورودی‌های بیرونی
- `--fetch-trades-days N`: دریافت معاملات عمومی Futures از endpoint تاریخچهٔ اجراهای Kraken؛ جهت aggressor از `takerOrder.direction` استخراج می‌شود. دانلود بالقوه سنگین است و پیش‌فرض خاموش است.
- `--trades-json`: به‌جای دریافت آنلاین، آرایهٔ معاملات با `timestamp`, `side` برابر buy/sell و `volume`.
- `--vpin-bucket-volume`: حجم هر باکت VPIN؛ بدون این مقدار VPIN محاسبه نمی‌شود، اما CVD و imbalance با معاملات معتبر قابل محاسبه‌اند.
- Funding تاریخی و basis تاریخی mark/spot به‌صورت خودکار از endpointهای عمومی Kraken دریافت می‌شوند؛ `--no-fetch-futures-context` این دریافت را خاموش می‌کند.
- `--futures-context-csv`: سری‌های تاریخی timestampدار Funding/OI/basis؛ ستون‌ها `timestamp,funding_rate,funding_rate_change_6,open_interest_change_6,open_interest_change_24,open_interest_price_divergence_24,futures_basis_pct`.
- `--vix-csv`: ستون‌های `timestamp,vix`.
- `--btc-iv-csv`: ستون‌های `timestamp,implied_vol`.

اتصال‌های بیرونی به زمان بسته‌شدن هر کندل و به‌صورت field-wise backward-asof انجام می‌شوند؛ دادهٔ آینده یا مقدار stale وارد مدل نمی‌شود. دادهٔ فعلی Open Interest به‌هیچ‌وجه برای گذشته کپی نمی‌شود؛ برای OI باید آرشیو تاریخی timestampدار تأمین شود. VIX و BTC IV نیز به فایل تاریخی معتبر نیاز دارند. هر کمبود در گزارش ثبت می‌شود.

## برچسب و ارزیابی
برای هر افق، بازده آینده به سه کلاس bullish، bearish و neutral تبدیل می‌شود. آستانه بر پایهٔ ATR موجود در لحظهٔ پیش‌بینی است؛ سپس کارایی مسیر قیمت و پایداری حرکت هم سنجیده می‌شود تا حرکت پرنوسان و رفت‌وبرگشتی به‌اشتباه روند پایدار نام نگیرد. حداقل path efficiency برابر 0.30 و حداقل directional persistence برابر 0.52 است. ارزیابی expanding walk-forward با بلوک‌های زمانی، purge برچسب‌های هم‌پوشان، و پردازش imputation/scaling داخل هر fold انجام می‌شود. گزارش شامل Precision/Recall/F1 هر کلاس، Accuracy، Balanced Accuracy، Macro F1، MCC، Log Loss، Multiclass Brier، پوشش کلاس‌ها و confusion matrix است؛ هر خانواده به‌تنهایی و حذف تک‌خانواده‌ای نیز سنجیده می‌شود. مدل ترکیبی با baseline سادهٔ اکثریت کلاس در هر fold مقایسه می‌شود. پذیرش هدف ۸۰٪ فقط با حداقل ۳۰۰ پیش‌بینی OOS، حداقل ۳۰ نمونهٔ واقعی برای هر کلاس، Accuracy و Balanced Accuracy حداقل ۸۰٪ و Recall حداقل ۸۰٪ برای تک‌تک کلاس‌ها صادر می‌شود.

## خروجی
`reports/motor_02/four_family_research.json`

اجرای پایه:
```bash
python -m scripts.four_family_research --symbol PF_XBTUSD --lookback-hours 8760

# با دریافت معاملات واقعی برای VPIN/CVD (حجم باکت VPIN باید جداگانه تعیین شود)
python -m scripts.four_family_research --symbol PF_XBTUSD --lookback-hours 8760 --fetch-trades-days 30 --vpin-bucket-volume 100
```

## محدودیت و معیار تکمیل
وجود ویژگی در کد به معنی در دسترس بودن داده یا مفید بودن آن نیست. معاملات، Funding و basis دارای مسیر دریافت عمومی هستند؛ OI تاریخی و BTC IV باید از آرشیوهای timestampدار جداگانه تأمین شوند. شاخص‌ها با walk-forward خارج از نمونه، مقایسه با baseline، آزمون تک‌خانواده‌ای و حذف خانواده‌ای سنجیده می‌شوند. Price-jump در حال حاضر یک proxy مبتنی بر realized/bipower variation است، نه آزمون آماری نهایی. رسیدن به ۸۰٪ هدف تضمین‌شده نیست و تنها با OOS کافی و پوشش هر سه کلاس قابل ادعاست. این موتور پژوهشی است و به موتور زنده یا اجرای سفارش متصل نیست.
