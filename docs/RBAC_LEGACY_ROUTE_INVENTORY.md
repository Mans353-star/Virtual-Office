# جرد المسارات القديمة وربطها بـ RBAC — MINTORA

- **المستودع:** `Mans353-star/Virtual-Office`
- **الفرع:** `mintora-security-audit-hardening`
- **المصدر:** `app.py` عند blob SHA `c5f4946d83ba24828c6650ecb315f43420fb5ee2`
- **تاريخ الجرد:** 2026-12-26
- **نطاق الجرد:** مسارات Flask المعرفة مباشرة على `app` في `app.py`. مسارات Blueprint الخاصة بـ `/api/v2` تُدار في `mintora_auth_v2.py` وليست ضمن قائمة decorators أدناه.
- **عدد decorators في app.py:** 108، منها **107 مسار API قديم**.

## نتيجة مراجعة نموذج الهوية القديم

مخزن الهوية القديم `mintora_tenants.py` يعرّف `tenant_users.role` بالقيم `owner/admin/member` ويربط المستخدم بـ `tenant_id` فقط. هذا لا يثبت أيّاً من `organization_id` أو `location_id` أو `department_id`. كما أن الحارس في `app.py` كان يتحقق من صلاحية جلسة المستخدم القديمة ووجود قاعدة بيانات المستأجر، لكنه لم يكن يعيد تحميل دور RBAC ونطاقه الدقيق لكل طلب قديم.

**القرار الأمني المرحلي:** لا تُحوّل `owner` أو `admin` أو `member` تلقائياً إلى دور RBAC؛ هذا تخمين غير آمن. إلى أن تتم مطابقة الهوية والنطاق واعتمادها في RBAC، تُرفض طلبات API من جلسات العملاء القديمة برمز `legacy_rbac_migration_required` وحالة HTTP 403. تبقى جلسة Super Admin/Platform Admin القديمة خاضعة للتحقق المستقل الحالي، وتبقى واجهة الجلسة وتسجيل الخروج متاحتين لاستعادة الحساب.

## مسار ترحيل الهوية القديمة الذي أضيف

أضيفت واجهتان محصورتان في جلسة Super Admin / Platform Admin:

- `GET /api/v2/admin/legacy-users`: جرد هويات العملاء القديمة دون كشف تجزئات كلمات المرور أو بيانات اعتمادها.
- `POST /api/v2/admin/legacy-users/<legacy_tenant_id>/<legacy_user_id>/migrate`: ترحيل هوية واحدة بعد تحديد `role_key` و`organization_id` و`location_id` و`department_id` صراحةً من مسؤول المنصة.

يحفظ النظام الربط في `legacy_identity_links` مع قيد فريد لهوية المستخدم القديمة، ويتحقق من تبعية الفرع والقسم للمؤسسة، ويرفض تعارض البريد مع هوية RBAC موجودة بدلاً من دمج حسابات تلقائياً. تُنسخ تجزئة كلمة المرور القديمة فقط (ولا تُقرأ أو تُعرض في API)، ويُنشأ للمستخدم حساب RBAC نشط بدور ونطاق صريحين. بعد نجاح الربط يُرفع `token_version` للهوية القديمة لإبطال جلساتها؛ وتُستخدم مقارنة الإصدار لجعل إعادة المحاولة آمنة.

**حد الترحيل الحالي:** نجاح ترحيل الهوية يسمح بتسجيل الدخول عبر `/api/v2/auth/login` ويمنحها واجهات RBAC التي اجتازت حمايتها فقط. لا يفتح هذا تلقائياً المسارات التشغيلية القديمة؛ تظل هذه المسارات محجوبة في التشغيل غير الاختباري إلى أن تُنقل كل عملية إلى حارس نطاق مناسب وتنجح اختبارات مسارها.

**عزل الاختبارات:** يسمح متغير `MINTORA_TEST_ALLOW_LEGACY_API=1` بالتوافق مع المسارات القديمة فقط عندما تكون `MINTORA_ENV=test`. في أي تشغيل آخر يكون المنع هو الوضع الافتراضي. اختبار أمني منفصل يطفئ هذا المفتاح ويتحقق من استجابة 403 لجلسة قديمة صحيحة شكلياً.

## مصفوفة التجميع الوظيفي واختبارات النطاق

التجميع الوظيفي، ومصدر مالك المورد المطلوب التحقق منه، وخوارزمية التفويض، ومصفوفة اختبارات CRUD للأدوار الأربعة موثقة في [`RBAC_LEGACY_FUNCTIONAL_MIGRATION_MATRIX.md`](RBAC_LEGACY_FUNCTIONAL_MIGRATION_MATRIX.md). هذا تصنيف وخطة تحقق فقط؛ لا يُعد أي مسار مفتوحاً أو مُرحّلاً بمجرد إدراجه فيها.

## قواعد الترحيل المطلوبة لكل مسار

1. تحديد مالك البيانات ومفتاح المؤسسة في قاعدة بيانات المستأجر.
2. إثبات علاقة المستخدم بالمؤسسة، ثم الفرع، ثم القسم من مصدر بيانات موثوق؛ لا تستنتجها من اسم الدور أو قيمة يرسلها العميل.
3. اعتماد تعيين RBAC صريح، والتحقق من تطابق `user_roles` مع نطاق المستخدم النشط.
4. نقل التفويض إلى حارس خادمي يعيد تحميل الهوية والدور والنطاق في كل طلب.
5. إضافة اختبارات مباشرة لكل طريقة HTTP، تشمل الوصول المسموح، وتجاوز المؤسسة، وتجاوز الفرع، وتجاوز القسم، ومعرّفات الموارد المباشرة، وعمليات التعديل/الحذف، والتدقيق.
6. إزالة المسار من قائمة المنع فقط بعد نجاح الاختبارات ومراجعة السلوك الفعلي.

## سجل المسارات

| سطر المصدر | الطرق | المسار | الدالة | الحالة |
|---:|---|---|---|---|
| 420 | GET | `/api/sandbox/status` | `sandbox_status_api` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 428 | GET | `/api/auth/session` | `auth_session` | Session introspection retained; grants no operational API access |
| 480 | POST | `/api/auth/login` | `auth_login` | Public authentication entry point; successful legacy login remains restricted to recovery/session functions |
| 526 | POST | `/api/auth/register` | `auth_register` | Public registration entry point; does not grant operational API access |
| 566 | POST | `/api/admin/tenants` | `admin_create_tenant` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 587 | GET | `/api/admin/audit-integrity/<tenant_id>` | `admin_audit_integrity` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 637 | GET | `/api/admin/tenants` | `admin_list_tenants` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 644 | PATCH | `/api/admin/tenants/<tenant_id>/status` | `admin_update_tenant_status` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 657 | PATCH | `/api/admin/tenants/<tenant_id>/offices/<int:office_id>/subscription` | `admin_update_tenant_office_subscription` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 709 | POST | `/api/admin/tenants/<tenant_id>/users/<user_id>/password` | `admin_reset_tenant_user_password` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 722 | GET | `/api/account/users` | `account_list_users` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 731 | POST | `/api/account/users` | `account_add_user` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 753 | PATCH | `/api/account/users/<user_id>/status` | `account_update_user_status` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 774 | POST | `/api/account/password` | `account_change_password` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 794 | POST | `/api/auth/logout` | `auth_logout` | Logout retained as a recovery path |
| 970 | POST | `/api/gmail/oauth/start` | `gmail_oauth_start` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 993 | GET | `/api/gmail/oauth/callback` | `gmail_oauth_callback` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1097 | GET | `/api/gmail/active` | `gmail_active_account` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1109 | GET | `/api/gmail/messages` | `gmail_list_messages` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1134 | GET | `/api/gmail/messages/<message_id>` | `gmail_get_message` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1150 | POST | `/api/gmail/messages/<message_id>/reply` | `gmail_reply_message` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1193 | GET, POST, DELETE | `/api/gmail/accounts/<connection_id>/quick-reply-allowlist` | `gmail_quick_reply_allowlist` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1220 | GET | `/api/gmail/accounts` | `gmail_list_accounts` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1229 | POST | `/api/gmail/accounts/<connection_id>/activate` | `gmail_activate_account` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1243 | PATCH | `/api/gmail/accounts/<connection_id>/visibility` | `gmail_update_visibility` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1264 | POST, DELETE | `/api/gmail/accounts/<connection_id>/access` | `gmail_manage_account_access` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 1285 | POST | `/api/gmail/accounts/<connection_id>/revoke` | `gmail_revoke_account` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2627 | GET | `/api/offices` | `list_offices` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2646 | GET | `/api/models` | `list_models` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2651 | GET | `/api/wallet/summary` | `customer_wallet_summary` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2788 | GET | `/api/wallet/export.csv` | `customer_wallet_export_csv` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2818 | GET, POST | `/api/wallet/topup-requests` | `wallet_topup_requests_api` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2854 | GET | `/api/openrouter/models` | `openrouter_model_catalog` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2878 | GET, PUT | `/api/admin/pricing/rate-card` | `platform_admin_model_rate_card` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2910 | GET | `/api/admin/models/free-catalog` | `platform_free_model_review_catalog` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2954 | GET | `/api/wallet/policy` | `wallet_policy_status` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 2981 | POST | `/api/wallet/policy/proposals` | `wallet_policy_create_proposal` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3045 | POST | `/api/wallet/policy/proposals/<proposal_id>/decision` | `wallet_policy_decide_proposal` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3072 | POST | `/api/wallet/policy/accept` | `wallet_policy_customer_accept` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3100 | POST | `/api/wallet/admin/fund-platform` | `wallet_admin_fund_platform` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3126 | POST | `/api/wallet/admin/topup-requests/<request_id>/approve` | `wallet_admin_approve_topup` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3150 | POST | `/api/wallet/admin/topup-requests/<request_id>/reject` | `wallet_admin_reject_topup` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3169 | GET | `/api/wallet/admin/reconciliation` | `wallet_admin_reconciliation` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3234 | GET | `/api/wallet/admin/summary` | `wallet_admin_summary` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3252 | GET | `/api/wallet/admin/reservations` | `wallet_admin_list_reservations` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3262 | GET | `/api/wallet/admin/spend-approvals` | `wallet_admin_list_spend_approvals` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3278 | POST | `/api/wallet/admin/spend-approvals/<approval_id>/decision` | `wallet_admin_decide_spend_approval` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3303 | POST | `/api/wallet/admin/reservations/<path:reservation_id>/release` | `wallet_admin_release_reservation` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3321 | GET | `/api/wallet/demo` | `demo_wallet_summary` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3573 | POST | `/api/wallet/preflight` | `wallet_preflight` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3684 | POST | `/api/wallet/preflight/confirm` | `confirm_wallet_preflight` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3840 | GET | `/api/office-logic/profiles` | `list_office_logic_profiles_api` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3888 | GET | `/api/offices/<int:office_id>/logic/history` | `office_logic_binding_history_api` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3908 | GET, PUT | `/api/offices/<int:office_id>/logic` | `office_logic_binding_api` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 3944 | GET, POST | `/api/office-factory/drafts` | `office_factory_drafts_api` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4020 | POST | `/api/office-factory/drafts/<int:draft_id>/sandbox-test` | `office_factory_sandbox_test_api` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4081 | POST | `/api/office-factory/drafts/<int:draft_id>/approve` | `approve_office_factory_draft_api` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4146 | POST | `/api/offices` | `create_office` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4183 | PUT | `/api/offices/<int:office_id>` | `update_office` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4213 | DELETE | `/api/offices/<int:office_id>` | `delete_office` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4288 | POST | `/api/manager/route` | `manager_route` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4445 | GET | `/api/manager/reviews` | `list_manager_reviews` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4462 | POST | `/api/manager/reviews/<int:review_id>/confirm` | `confirm_manager_review` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4568 | GET | `/api/hr/requests` | `list_hr_requests` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4659 | POST | `/api/hr/requests/<int:request_id>/approve` | `approve_hr_request` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 4706 | GET | `/api/tasks` | `list_tasks` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6031 | GET, POST | `/api/tasks/<int:task_id>/storage` | `result_storage_api` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6168 | GET | `/api/tasks/<int:task_id>/export` | `export_task` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6211 | GET | `/api/export/all` | `export_all` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6219 | GET | `/api/export/office/<int:office_id>` | `export_office` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6228 | GET | `/api/log` | `list_log` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6242 | GET | `/api/tasks/<int:task_id>/log` | `task_log` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6251 | POST | `/api/tasks/<int:task_id>/feedback` | `submit_task_feedback` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6297 | GET | `/api/learning/lessons` | `list_institutional_lessons` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6329 | POST | `/api/learning/lessons` | `create_institutional_lesson` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6370 | POST | `/api/learning/lessons/<int:lesson_id>/approve` | `approve_institutional_lesson` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6405 | GET | `/api/company-brain/entries` | `company_brain_list_entries` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6422 | POST | `/api/company-brain/entries` | `company_brain_create_entry` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6438 | POST | `/api/company-brain/entries/<entry_id>/decision` | `company_brain_decide_entry` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6462 | GET | `/api/company-brain/ingestion` | `company_brain_ingestion_list` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6477 | POST | `/api/company-brain/ingestion` | `company_brain_ingestion_stage` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6498 | POST | `/api/company-brain/ingestion/<item_id>/decision` | `company_brain_ingestion_decision` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6525 | GET | `/api/approval-center/requests` | `approval_center_list` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6540 | POST | `/api/approval-center/requests` | `approval_center_create_request` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6559 | POST | `/api/approval-center/requests/<approval_id>/decision` | `approval_center_decide_request` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6584 | POST | `/api/approval-center/requests/<approval_id>/execute` | `approval_center_execute_request` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6623 | GET | `/api/human-approvals` | `list_human_approvals` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6642 | GET | `/api/tasks/<int:task_id>/human-approval` | `get_task_human_approval` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6655 | POST | `/api/tasks/<int:task_id>/human-approval` | `resolve_task_human_approval` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6799 | GET | `/api/images/models` | `image_generation_models` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6816 | POST | `/api/images/quote` | `quote_image_generation` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 6909 | POST | `/api/images/generate` | `generate_image` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7060 | POST | `/api/media/jobs` | `create_media_job` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7099 | GET | `/api/media/jobs/<job_id>` | `get_media_job` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7119 | GET | `/api/search` | `search_current_tenant` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7143 | GET | `/api/learning/summary` | `learning_summary` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7170 | POST | `/api/tasks` | `create_task_for_office` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7242 | POST | `/api/tasks/<int:task_id>/status` | `set_status` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7265 | POST | `/api/tasks/<int:task_id>/run` | `run_task` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7320 | DELETE | `/api/tasks/<int:task_id>` | `delete_task` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7515 | POST | `/api/upload` | `upload_files` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7569 | GET | `/api/files` | `list_files` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7577 | GET | `/api/files/<which>/<int:fid>` | `get_file` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 7829 | GET | `/api/tools` | `list_tools` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 8425 | GET | `/api/skills` | `list_skills` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 8439 | GET | `/api/voice` | `voice_get` | Legacy handler; tenant sessions default-denied pending RBAC migration |
| 8445 | POST | `/api/voice` | `voice_set` | Legacy handler; tenant sessions default-denied pending RBAC migration |

## مسارات Blueprint القديمة خارج app.py

أضيفت إلى الجرد أيضاً مسارات لوحة إدارة المنصة المعرفة في `platform_usage_routes.py`. هي مخصصة لـ Platform/Super Admin، ويظل الحارس العام يتحقق من جلسة المنصة قبل وصول الطلب إليها:

| الطرق | المسار | الدالة | الحالة |
|---|---|---|---|
| GET | `/api/admin/directory` | `admin_directory` | Platform Admin only |
| GET | `/api/admin/administrators` | `admin_administrators` | Platform Admin only |
| GET | `/api/admin/audit` | `admin_audit` | Platform Admin only |
| GET | `/api/admin/overview` | `admin_overview` | Platform Admin only |
| GET | `/api/admin/usage/summary` | `admin_usage_summary` | Platform Admin only |
| GET | `/api/admin/usage/trends` | `admin_usage_trends` | Platform Admin only |
| GET | `/api/admin/usage/monthly-export` | `admin_usage_monthly_export` | Platform Admin only |
| GET | `/api/admin/compliance/monthly-export` | `admin_compliance_monthly_export` | Platform Admin only |

## استثناءات وحدود واضحة

- `/api/auth/login` و`/api/auth/register` و`/api/auth/session` و`/api/auth/logout` هي مسارات دورة حياة الهوية القديمة؛ لا يمنح نجاح تسجيل الدخول حق استخدام المسارات التشغيلية القديمة.
- المسارات الخاصة بإدارة المنصة لا تصبح متاحة لمستخدمي العملاء؛ تظل بحاجة إلى جلسة Platform/Super Admin صالحة وفحوصها الخاصة.
- هذا الجرد يثبت تسجيل المسارات ومواقعها البرمجية، لكنه **لا يثبت اكتمال تحليل كل استعلام بيانات أو كل علاقة مورد بنطاقه**.
- لا توجد موافقة على فتح المرحلة الرابعة. تظل بوابتها مغلقة حتى إكمال الترحيل، واجتياز مصفوفة الأدوار الأربعة على جميع المسارات، وتوافر سجلات CI ناجحة.

## بوابة القبول لإغلاق هذه القائمة

- [ ] استخراج مصدر نطاق موثوق لكل مستخدم قديم.
- [ ] ترحيل هويات العملاء دون إنشاء هويات مكررة أو توسيع صلاحيات.
- [ ] تحديد org/location/department لكل مورد قديم.
- [ ] تغطية كل مسار وطريقة HTTP باختبارات صلاحيات ونطاق.
- [ ] إثبات default-deny للمسارات غير المدرجة/غير المفحوصة.
- [ ] مراجعة سجلات التدقيق وفشل المنع.
- [ ] تشغيل CI الكامل على هذا الفرع فقط.
- [ ] موافقة مستقلة على فتح المرحلة الرابعة.
