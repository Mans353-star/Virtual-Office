# المرحلة الثانية — مواصفات تنفيذ الميزانيات والمطابقة الموحدة وتهيئة Staging

**الحالة:** تجهيز فني تنفيذي على فرع Staging؛ لا توجد تغييرات تشغيلية أو بيانات إنتاج.
**الفرع:** `staging/phase2-budget-reconciliation`
**نقطة الانطلاق:** `ba40cb4d20e76df4672855dc40866b88b534c5ba`
**الهدف:** إغلاق فجوات الميزانية اليومية/الشهرية/غير المحدودة، وإثبات مطابقة سجل المحفظة مع سجل استهلاك المزود على مستوى الحدث والمستأجر والفترة.

## 1. نتائج مراجعة الكود الحالية

1. `_wallet_daily_token_snapshot()` في `app.py` يقرأ `MINTORA_TOKEN_DAILY_LIMIT` ويجمع `reserved_tokens` بحالات pending/submitted/charged من قاعدة بيانات المستأجر الحالية. هذا حد يومي للتوكنات، وليس حدًا ماليًا/وحدات محفظة، ولا يظهر منه وجود ميزانية شهرية موحدة.
2. لا توجد مفاتيح أو مسارات تنفيذ واضحة باسم daily/monthly budget أو unlimited budget في مسار المحفظة الحالي.
3. حجز المحفظة يتم عبر `reserve_wallet_units()` قبل استدعاء المزود، ثم تسويته من استهلاك المزود عند توافر usage موثوق. هذا يوفر نقطة صحيحة لفرض حدود وحدات المحفظة، لكن لا يطبق حاليًا سياسة ميزانية يومية/شهرية.
4. `/api/wallet/admin/reconciliation` يجمع إجماليات شهرية من `platform_usage_ledger` و`wallet_ledger`، ويقارن إجمالي الوحدات وعدد الاستدعاءات، لكنه لا يطابق كل حدث باستخدام معرف ثابت مشترك. كما أن أحداث المزود غير المسعّرة تجعل الحالة INCOMPLETE، والحجوزات المعلقة تجعل الحالة REVIEW؛ وهذا اتجاه صحيح لكنه لا يثبت اكتمال المطابقة.
5. مسار تسجيل استهلاك المزود يبني `event_id` من tenant/task/provider/request ID عندما يكون provider request ID متاحًا، لكنه يستخدم UUID عند غيابه؛ لذلك لا يجوز افتراض إمكانية مطابقة كل حدث دون توحيد مفتاح الربط وتوثيق حالات missing/duplicate events.
6. `wallet_ledger.py` يحتوي على دفتر مزدوج append-only وحماية من الرصيد السالب وحجوزات pending/submitted وتسوية actual usage، مع حماية من استهلاك الحجوزات الأخرى. يجب الحفاظ على هذه الضمانات وعدم تجاوزها في أي طبقة ميزانية جديدة.

## 2. نموذج سياسة الميزانية الموحد

تنفذ السياسة في دفتر المنصة/مخزن حوكمة مستقل عن قاعدة بيانات كل مستأجر، وتربط دائمًا بـ tenant ID الموثق من الجلسة أو سياق العامل، وليس من request body.

الحقول المقترحة:
- `tenant_id`، `period_type`: daily/monthly، `limit_units`، `currency_or_unit`.
- `unlimited_enabled` كحالة صريحة مستقلة، لا كقيمة صفرية أو null.
- `effective_from`، `effective_to`، `status`، `version`، `policy_sha256`.
- `created_by`، `approved_by`، `reason`، `created_at`.
- سجل أحداث append-only لكل تعديل/تفعيل/تعطيل/تجاوز مرفوض.

قواعد إلزامية:
1. Deny by default: غياب سياسة صالحة لا يعني unlimited.
2. لا يُسمح بـ unlimited إلا بتفعيل صريح من Platform Superadmin، مع سبب وموافقة بشرية وتاريخ انتهاء أو مراجعة دورية.
3. الميزانية اليومية والشهرية تطبق على وحدات Mintora المسعّرة، مع الاحتفاظ بحد token quota اليومي الحالي كحاجز منفصل.
4. الحجز ذري داخل transaction واحدة: المتاح = الحد - الاستهلاك المسوّى - الحجوزات المفتوحة للفترة. يمنع السباق بين الطلبات المتزامنة.
5. يجب حجز الحد اليومي والشهري معًا قبل أي اتصال بمزود؛ فشل أحدهما يلغي الاثنين.
6. عند انتهاء/فشل المهمة قبل استدعاء المزود، تُحرر الحجوزات. بعد استدعاء المزود، لا تُحرر كأنها لم تحدث؛ تنتظر بيانات usage أو تدخل حالة reconciliation review.
7. عند تجاوز الاستهلاك الفعلي للحجز، تتم التسوية فقط إن ظل الحد والرصيد يسمحان، وإلا تسجل حالة تجاوز غير مسوّاة وتمنع تشغيلًا جديدًا؛ لا يسمح برصيد سالب.
8. لا يسمح للعميل أو HR بتغيير حد الميزانية أو تفعيل unlimited. التغيير محصور بإدارة المنصة وبموافقة موثقة.

حالات الميزانية:
- `ACTIVE`: تحت الحد ويمكن الحجز.
- `WARNING`: وصل الاستهلاك إلى 80% (تنبيه فقط).
- `CRITICAL`: وصل إلى 90% (تنبيه عاجل).
- `BLOCKED_DAILY` / `BLOCKED_MONTHLY`: لا يسمح بحجز جديد.
- `BLOCKED_INSUFFICIENT_BALANCE`: الرصيد المتاح لا يغطي الحجز.
- `UNLIMITED_APPROVED`: لا يعمل إلا مع سجل تفويض ساري ومثبت.
- `RECONCILIATION_HOLD`: استهلاك مزود غير محسوم أو غير مسعّر.

## 3. عقد الاستجابة الموحد

يجب أن ترجع كل واجهات preflight/إنشاء المهمة/التنفيذ نفس رموز الحالة دون تسريب أسماء المزود أو الأدوات الداخلية:
- `BLOCKED_INSUFFICIENT_BALANCE`
- `BLOCKED_DAILY_BUDGET`
- `BLOCKED_MONTHLY_BUDGET`
- `BLOCKED_UNPRICED_USAGE`
- `BLOCKED_RECONCILIATION_HOLD`

تتضمن الاستجابة للعميل: `code`، رسالة عربية آمنة، `retry_after` عند انطباقها، وملخص المتاح/المستهلك فقط إذا كان ضمن نفس المستأجر. تفاصيل المزود وrequest IDs والبصمات تبقى في واجهة إدارة المنصة.

## 4. المطابقة الموحدة — event-level reconciliation

ينبغي إضافة مفتاح داخلي ثابت مشترك لكل محاولة استهلاك:
- `usage_event_id` يُنشأ قبل الاتصال ويُمرر إلى reservation وسجل usage.
- `tenant_id`، `task_id`، `attempt_id`، provider/model، policy version، rate version.
- provider request ID عند توافره، مع عدم اعتباره المفتاح الأساسي الوحيد.
- input/output/cached tokens، provider USD costs، Mintora units، source، timestamps.
- status: reserved/submitted/provider_reported/priced/settled/released/unpriced/duplicate/missing.

معايير المطابقة:
1. مطابقة واحد-إلى-واحد عبر `usage_event_id`؛ لا تكتفِ بتساوي الإجماليات.
2. كشف missing provider events، duplicate provider request IDs، duplicate ledger settlements، usage بلا reservation، reservation بلا usage، اختلاف tenant/task، اختلاف policy/rate version.
3. مطابقة إجمالي الوحدات وعدد الاستدعاءات لكل مستأجر/مزود/موديل/فترة بعد مطابقة الأحداث الفردية.
4. لا تُعد الحالة MATCH إذا وجدت event غير مسعّرة، مفقودة، مكررة، بلا reservation، أو حجز معلّق بعد مهلة التسوية.
5. فصل `simulated` عن `provider_reported` دائمًا؛ لا تدخل المحاكاة في المطابقة المالية.
6. أي فرق أو حالة غامضة ينتج `REVIEW` أو `INCOMPLETE` مع سبب محدد، ولا ينشئ قيد خصم تلقائيًا لتسوية الفرق.
7. لا يتم تعديل السجلات التاريخية؛ التصحيح بقيد عكسي/تسوية جديدة append-only مع actor/reason/evidence.

## 5. خطة Staging المعزولة

يجب إنشاء بيئة منفصلة لا تشارك أي مسار أو اعتماد مع الإنتاج:
- `MINTORA_ENV=staging`.
- `MINTORA_DISABLE_EXTERNAL_INTEGRATIONS=1`، مع mock-only provider adapters.
- مسارات منفصلة وفارغة لكل من tenant registry/data، platform admin DB، wallet DB، provider usage DB، uploads، outputs، sandbox.
- مفاتيح جلسات/توقيع وهمية مستقلة لا تُنسخ من الإنتاج.
- تعطيل Gmail/Drive/WhatsApp/Payments/GCS وأي webhook أو provider call خارجي.
- بيانات tenants اصطناعية فقط: Tenant A وTenant B، حساب إدارة منصة اختباري، وأرصدة وهمية.
- فحوص startup fail-closed تتحقق من أن كل المسارات تحت مجلد Staging المخصص، ولا تشير إلى ملفات أو مجلدات الإنتاج.
- يمنع استيراد نسخة قاعدة بيانات الإنتاج أو نسخ ملفات uploads/outputs الحقيقية.
- CI يجب أن يخصص مسارات مؤقتة فريدة لكل job ويثبت عدم وجود أي اتصال خارجي.

**تنبيه:** نجاح CI ذي المسارات المؤقتة لا يثبت وجود خادم Staging مستضاف أو إعداد DNS/TLS/سرية بيئته. هذه العناصر تحتاج تحققًا تشغيليًا منفصلًا ولا يمكن استنتاجها من نجاح الاختبارات.

## 6. اختبارات القبول المطلوبة

### الميزانيات
- daily cap وmonthly cap كلٌ على حدة ومعًا.
- حجز متزامن عند بقاء وحدات تكفي لطلب واحد فقط؛ يجب أن ينجح طلب واحد فقط.
- تحرير الحجز قبل الاتصال بالمزود.
- الاحتفاظ بالحجز بعد provider call عند غياب usage.
- عدم تجاوز الحجز لميزانية مستأجر آخر.
- unlimited disabled افتراضيًا، وتفعيله يحتاج Platform Superadmin + approval + reason + expiry.
- تغيير tenant_id في body لا يغير الميزانية المحسوبة.
- الوصول إلى 80% و90% ينتج تنبيهات، ولا يتجاوز حد المنع.
- جميع مسارات المهمة ترجع code موحدًا.

### المطابقة
- تطابق event كامل، وتطابق جزئي، واستهلاك بلا reservation، وحجز بلا provider event.
- duplicate event وduplicate provider request ID.
- unpriced model، missing provider request ID، وتكرار retry.
- فرق في tenant/task/policy/rate version.
- استهلاك فعلي أعلى من reservation أو الميزانية.
- simulated لا يختلط مع provider_reported.
- audit append-only، مع إثبات عدم تعديل السجلات السابقة.

### العزل
- Tenant A لا يقرأ ميزانية أو usage أو حجوزات Tenant B.
- لا توجد مسارات قواعد بيانات مشتركة مع الإنتاج.
- لا اتصالات خارجية في الاختبارات.
- لا أسرار إنتاج داخل إعدادات Staging أو artifacts أو logs.

## 7. ترتيب التنفيذ بعد هذه المواصفات

1. إضافة مخطط policy/reservation/audit إلى مخزن Staging مستقل مع migrations آمنة قابلة للتكرار.
2. إضافة budget evaluator وحجز ذري daily+monthly.
3. ربط evaluator بمسار preflight وبمسار تنفيذ المزود قبل الاتصال.
4. إضافة واجهات Platform Admin فقط لتعيين السياسات ومراجعة الاستخدام؛ لا واجهة تعديل للعميل أو HR.
5. إضافة usage_event_id موحد وربط wallet reservation بسجل provider usage.
6. إعادة بناء reconciliation ليعرض event-level exceptions ويصدر MATCH فقط عند اكتمال الأدلة.
7. اختبارات عزل/تزامن/إعادة محاولة/إلغاء/فشل المزود ثم CI كامل.
8. مراجعة بشرية للنتائج قبل نقل أي تغيير أو إعداد إلى بيئة أخرى.

## 8. ضوابط الحوكمة الديناميكية للأدوات والمهارات

- هذه المرحلة لا تنشئ Tools أو Skills جديدة ولا تغيّر bindings أو grants.
- تظل الأصول التجريبية محصورة في Platform Admin/Sandbox.
- وجود binding لا يمنح صلاحية، ولا يسمح أي grant ضمني أو wildcard.
- أي تشغيل لاحق يجب أن يعيد فحص grant المستأجر والإصدار والبصمة والنطاق والمدة قبل التنفيذ.
- لا يُسمح بتحميل handlers أو Python أو shell من قاعدة البيانات؛ التنفيذ عبر allowlist ثابتة فقط.
- اختبارات الميزانية والمطابقة لا تكشف IDs أو executor keys أو أسماء أصول تجريبية للعميل.

## 9. ما تم وما لم يتم

**تم في هذا الالتزام:** إضافة مواصفات التنفيذ والقبول والعزل إلى فرع Staging مستقل، اعتمادًا على مراجعة الملفات الحالية.

**لم يتم:** تعديل runtime أو migrations أو قواعد البيانات، إنشاء ميزانيات فعلية، تفعيل unlimited، منح أدوات/مهارات لعملاء، نشر Staging مستضاف، استيراد بيانات إنتاج، أو تغيير أي إعداد إنتاج.

**بوابة الإغلاق:** لا تعتبر المرحلة الثانية مكتملة حتى تنفيذ البنود البرمجية أعلاه ونجاح اختبارات القبول وCI على نفس رأس الفرع، ثم مراجعة بشرية منفصلة.
