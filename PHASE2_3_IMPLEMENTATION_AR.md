# Mintora Phase 2–3 implementation notes

## Phase 2 — Manager AI and routing workflow

The existing V6 backend already had an LLM manager route, a seven-role office pipeline, model selection/fallback inside agent execution, QA monitoring, manager review, and task event logging. This branch adds a deterministic routing fallback for manager-provider failures:

- It compares normalized task text against office specialty/slug terms.
- It routes only when there is a non-zero, uniquely highest match.
- Ambiguous/no-match cases are escalated instead of guessed.
- The task log records whether deterministic fallback was used.

This is a conservative keyword fallback, not semantic understanding. It must not be treated as equivalent to a successful Manager AI plan.

## Phase 3 — Evaluation Flywheel / Detection

Added persistent records for:
- Per-task QA score and pass/fail.
- Task type and complexity.
- Hallucination and critical-error flags (currently default to false/zero; no automatic detector is claimed).
- Revision count and QA issues.
- Owner feedback (1–5 rating, accepted/rejected, notes, root cause).
- Institutional lessons with office/type, source task, confidence and active state.

New owner-authenticated endpoints:
- `POST /api/tasks/<task_id>/feedback`
- `GET /api/learning/lessons?office_id=<id>&limit=<n>`
- `POST /api/learning/lessons`
- `GET /api/learning/summary`

## Important boundaries

- Feedback and lessons are stored as operational records; they do not train model weights or silently modify prompts/code.
- Lesson retrieval is exposed, but automatic injection into every future prompt and evidence-based success prediction remain follow-up work.
- Hallucination/critical-error fields are schema-ready but are not yet automatically detected. A false value means “not detected/recorded”, not proof that none occurred.
- Lesson content should not contain passwords, API keys, personal data or confidential client material. Field-length limits are not encryption.
- SQLite and the current in-process task runner remain single-instance oriented.
- The authenticated APIs inherit the existing Flask session and CSRF boundary.

## Verification status

The new tests are included in the GitHub Actions pytest suite. Do not mark these phases complete until CI passes on the resulting commit and local login/configuration is verified on the owner's machine. No live provider test is implied.


---

## تحديث التنفيذ الفعلي — 24 ديسمبر 2026

### المرحلة الثانية — المحفظة والرصيد والامتثال التشغيلي

تم تنفيذ الأساس البرمجي التالي على فرع `mintora-security-audit-hardening`:

1. المحفظة صفحة مستقلة داخل التطبيق، وليست مكتباً تشغيلياً ولا تدخل في عدّ المكاتب الـ18 أو سجل المكاتب.
2. تقدير تكلفة المهمة ووحدات Mintora والتوكنز المتوقعة قبل التنفيذ، مع طلب موافقة العميل. في الإنتاج لا يبدأ الطلب إذا لم تكفِ حصة التوكنز أو رصيد وحدات Mintora.
3. حجز وحدات قبل كل استدعاء فعلي للمزود، ثم تسوية الخصم على أساس بيانات الاستخدام التي أبلغ عنها المزود. عند تعذر إثبات نتيجة الاستدعاء يبقى الحجز معلقاً للمراجعة ولا يُحرر تلقائياً.
4. دفتر مركزي مستقل بوحدات Mintora، بقيد مزدوج وحركات غير قابلة للتعديل أو الحذف، ومفاتيح idempotency لمنع التكرار.
5. طلب الشحن من مالك حساب العميل بمرجع إيصال؛ ثم تسجيل تمويل حساب المنصة بعد مراجعة الإيصال؛ ثم تحويل يدوي من حساب المنصة إلى حساب العميل بموافقة المدير العام. لا توجد بوابة دفع حية أو تحويل تلقائي.
6. عمليات التمويل والتحويل والرفض وتحرير الحجوزات المعلقة متاحة عبر وحدة المحفظة فقط، مع صلاحيات مدير المنصة وسجل أحداث. تحرير الحجز يتطلب تأكيداً صريحاً وسبباً يثبت عدم الخصم.
7. صفحة العميل تعرض الاستخدام الفعلي المبلغ عنه من المزود منفصلاً عن المحاكاة، حسب المزود والموديل، مع حصة التوكنز وسجل المعاملات والحجوزات وطلبات الشحن.
8. ملخص المحفظة مقيّد بمعرّف العميل الحالي؛ لا يقبل معرف عميل من المستخدم لتجاوز العزل.
9. أضيف ملف قاعدة المحفظة إلى `.gitignore` وإلى مسار النسخ الاحتياطي المشفر والاستعادة المرحلية.
10. مركز الامتثال التشغيلي يظل منفصلاً عن محفظة العميل: الأول للمراجعة المركزية، والثانية لرصيد العميل وحركاته واستهلاكه.
11. أضيفت مراجعة قراءة فقط للمدير العام تطابق وحدات الاستخدام المبلغ عنها من المزود مع خصومات دفتر المحفظة، وتظهر الفروق والحجوزات المعلقة والاستهلاك التقديري دون تعديل أي رصيد تلقائياً.

**قيود تشغيل مقصودة:** لا يوجد تكامل دفع إلكتروني حي. المبالغ النقدية تُسجل كمرجع إيصال ومبلغ وعملة، أما تحويل وحدات Mintora فيحدده المدير العام يدوياً بعد مراجعة الإيصال. لا تُرسل رسائل خارجية تلقائياً ولا يحدث شحن تلقائي أو تغيير موديل تلقائي.

### المرحلة الثالثة — المراجعة والجودة والتعلم

بدأ تنفيذ المرحلة الثالثة بالتغييرات التالية:

1. مراجع الجودة يخرج أعلاماً صريحة ومنفصلة لاكتشاف الادعاءات غير المدعومة والأخطاء الحرجة، مع دليل نصي لقرار المراجعة.
2. لا تكفي الدرجة المرتفعة لاعتماد المهمة إذا ظهر علم هلوسة أو خطأ حرج؛ يتم منع الاعتماد وإتاحة السبب في نتيجة المهمة.
3. تُحفظ حالة اكتمال الكشف والدليل وإصدار المراجع. المهام البسيطة غير الداخلة في عينة المراجعة تُعلّم `not_sampled` ولا تُسجل على أنها خالية من الأخطاء.
4. الدروس الناتجة عن تقييم العميل أو إضافات المشرف تُنشأ كمسودات غير نشطة. لا تدخل في توجيه أي مهمة لاحقة إلا بعد اعتماد مالك الحساب، ويُسجل المعتمد وتوقيت الاعتماد.
5. الدروس المعتمدة تبقى داخل قاعدة بيانات العميل نفسها ولا تُشارك بين العملاء.

**ما زال مطلوباً لإغلاق المرحلة الثالثة:** التحقق من نتائج CI النهائية على رأس الفرع الحالي، وتوسيع اختبارات كشف الجودة بحالات واقعية إضافية، ثم مراجعة سجلات التقييم والتعلم بعد التشغيل. المراجع الذكي أداة كشف مساعدة وليس ضماناً رياضياً لاكتشاف كل هلوسة؛ لذلك تبقى الأدلة والمراجعة البشرية جزءاً من الحوكمة.


**حدّ مالي يجب عدم الخلط فيه:** دفتر المحفظة الحالي يحاسب وحدات Mintora بقيد مزدوج، ويحفظ مبلغ الإيصال والعملة ومرجعه في سجل المعاملة. لكنه لا يعرض حتى الآن رصيداً نقدياً قابلاً للسحب أو كشفاً بنكياً بعملة EGP/USD؛ هذا متوقف عمداً إلى حين اعتماد سياسة التحويل بين العملة ووحدات Mintora ومصدر إثبات الدفع. لا توجد أرقام نقدية تقديرية تُعرض على العميل على أنها رصيد حقيقي.


### نتيجة التحقق على رأس الفرع

على الالتزام `f410a5315e04ecd4fec51c13bd705cad25c85188` نجح GitHub Actions بالكامل:
- 311 اختبار وحدة وتكامل ناجحاً.
- 88 اختباراً لمسارات Flask ناجحاً.
- تغطية الوحدات 86.73%، وتغطية المسارات 52.25% (والحد الأدنى المطلوب 45%).
- نجح فحص HTML/CSS/JavaScript، وتجميع Python، واختبار التكامل التطبيقي، وRuff، وBandit عالي الخطورة.

**الحالة:** أساس المرحلة الثانية الخاص برصيد وحدات Mintora والتحذير المسبق والحجز والتسوية والشحن اليدوي والمراجعة قابل للاعتماد على الفرع بعد نجاح الاختبارات. المرحلة الثالثة دخلت التنفيذ الأساسي، ولا تزال بحاجة إلى تقييم تشغيل حي على مزودين وبيانات فعلية قبل إعلان إغلاقها.
