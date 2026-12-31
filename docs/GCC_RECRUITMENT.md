# GCC recruiting: product decisions and pilot plan

December 2026 | UAE and Saudi Arabia first, with shared Gulf workflows

## What the market comparison changed

These are advertised capabilities, not independently tested performance or accuracy claims.

| Signal | SmartHR response |
| --- | --- |
| [ZenATS](https://www.zenhr.com/en/modules/applicant-tracking-system) advertises bilingual career pages. [Bayzat Saudi Arabia](https://www.bayzat.com/sa-en/applicant-tracking-system) also offers an Arabic HR interface. | Start with the public form, including preview, consent, file selection, confirmation and recovery. An Arabic recruiter workspace remains a gap. |
| [Bayt](https://www.bayt.com/en/employers/find-candidates/) offers localized sourcing and WhatsApp outreach. | Let recruiters paste one bilingual invitation into the channel they choose. Do not send messages automatically or export contacts. |
| [Talentera's MENA review](https://www.talentera.com/en/blog/recruitment-technology-trends-2026-mena/) highlights skills evidence and recruitment outcomes. [Bayt](https://www.bayt.com/en/employers/ai-match/) promotes match explanations. | Collect practical availability information separately from qualifications. Measure whether candidates meet the requirements, not how many results a model can fill. |

## Recruiter walkthrough

1. In Job Applications, create or edit a role. Enable **Add an Arabic version** to write the Arabic title, description and custom questions. Review both versions, including compensation, before saving. A translation is bound to its source question, not just its row number. Recruiter text is never machine-translated.
2. Pick the actual pay currency and period. AED, SAR, QAR, KWD, BHD and OMR are suggested. Pay precision remains the existing two decimal places.
3. Add relevant Gulf screening questions one at a time. All remain optional and editable. Only unmodified presets have a built-in Arabic version. Do not request identity numbers or documents here.
4. Preview both languages. Publish and use **Copy bilingual invite**. It contains the public role title, location and two links to the same job, not applicant data. The usual single-link button still works.
5. The candidate can switch in place. The file and answers stay in that tab, not in persistent browser storage. The explicit link language overrides the browser preference. Native browser prompts may follow the device language.
6. Review answers manually. Choose the correct Gulf city when scheduling. A 10:00 interview in Dubai or Muscat is 06:00 UTC; in Riyadh, Kuwait City, Manama or Doha it is 07:00 UTC.

7. Switch the applicant review table to Arabic using **العربية**. Recruiter-written answers and candidate text remain unchanged. **Hires CSV** exports only name, email and role for hired applicants in this workspace, for tenant admins and super admins. It does not sync to an external HR system.

## Search consistency

Recognized bilingual briefs share one scoring input only when the full brief and strict criteria agree. For example, "Network engineer in KSA with at least 2 years of experience. Required skills: CCNA." and "مهندس شبكات في السعودية بخبرة لا تقل عن سنتين. المهارات المطلوبة: سي سي إن إيه." reuse one verified assessment for the same document version, workspace, keywords, model and prompt. Extra conditions, unsupported wording or a custom title bypass this shortcut. The underlying model may still vary when a fresh assessment is required. Identical scores measure consistency, not hiring accuracy.

## Candidate booking pilot

Opt in per deployment: apply `deploy/vps/migrations/20261229_booking_pilot.sql` and set `SMARTHR_BOOKING_PILOT=1`. A tenant or super admin with delegated Outlook mail and calendar access can open **Job Applications**, shortlist an applicant, choose **Self-booking**, confirm the role time zone and copy the private link. Share it only with the applicant. Creating a link does not send an invitation. Never include the URL or verification code in support tickets or analytics.

Before showing times, the applicant requests a six-digit code sent only to the email on the application. Each code lasts 10 minutes, with five attempts, one send per minute and at most five sends per link. A new code replaces the previous one. Changing the application version or removing the shortlist status invalidates access. If verification expires, request a fresh code and reselect the time.

Links last 48 hours. Replacing an unused link invalidates it. The organizer's default Outlook calendar and scheduled SmartHR interviews are checked again on submission. Slots run tomorrow through seven days out, with at least 12 hours of notice. Starts are hourly from 09:00 through 16:00, 30 minutes per interview, with a 15-minute buffer. Dubai excludes Saturday/Sunday and Riyadh excludes Friday/Saturday. No app-only mailbox fallback.

Before public activation, check delivery, time zone and cancellations in a controlled real calendar. A reserved slot without an interview ID indicates a possible remote write. Have the organizer reconcile it against Outlook and SmartHR before any retry. Do not blindly release holds. Database reservations serialize competing pilot bookings, not unrelated writes made directly in Outlook. To suspend new bookings, turn off the flag; keep reservations for reconciliation.

## Next experiments, in priority order

| Pilot | Evidence to collect before rollout |
| --- | --- |
| Bilingual matching evaluation | Have two recruiters label matched Arabic and English queries for real role families such as facilities maintenance, cybersecurity and enterprise sales. Test alternate city spellings, GCC-wide travel versus current location, Arabic numerals, and required versus preferred licences. Compare precision at 10, missing qualified applicants, filter leakage, median and p95 time, and tokens against the existing ranker. Do not ship a change that leaks scope or weakens exact matches. |
| Localized job authoring | Offer separate recruiter-approved Arabic and English title, description and custom question fields. Use stable question IDs and versioned snapshots. Require review of compensation and role terms in both languages. Test application completion on mobile by language without logging CV contents. |
| Candidate self-scheduling | Use expiring single-use links, free/busy checks and a final slot recheck. Simulate two applicants choosing the same slot, cancelled interviews and expired calendar access. Track scheduling time and duplicate events. |
| Employer operations | Pilot an Arabic recruiter workspace and role-restricted export to onboarding. Have UAE and Saudi advisers review country-specific notices, retention, access/deletion handling and any national workforce reporting before adoption. Do not infer nationality, eligibility or work rights from a name, language, phone or address. |

Privacy review starting points: [UAE government data protection overview](https://u.ae/en/about-the-uae/digital-uae/data/data-protection-laws) and [Saudi SDAIA guide for controllers and processors](https://dgp.sdaia.gov.sa/wps/wcm/connect/f579bc32-fda8-47bd-bc6f-66b8cb77985c/ENG-Guide%2Bto%2Bthe%2Bsaudi%2BPDP%2Blaw%2Bfor%2Bcontrollersprocessors.pdf?CACHEID=ROOTWORKSPACE-f579bc32-fda8-47bd-bc6f-66b8cb77985c-q1h56Hb&CONVERT_TO=url). This release does not certify compliance or integrate with government systems.
