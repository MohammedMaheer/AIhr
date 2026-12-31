(function () {
    'use strict';
    const esc = value => (window.escapeAttr || window.escapeHtml)(String(value ?? ''));
    const statuses = ['received', 'reviewing', 'shortlisted', 'rejected', 'hired', 'withdrawn'];

    // Only exact preset text is bilingual. Recruiter edits remain verbatim.
    const gulfQuestions = [
        ['When could you start, including any notice period?', 'متى يمكنك بدء العمل مع احتساب فترة الإشعار؟'],
        ['Would you need to relocate to work at the advertised location?', 'هل تحتاج إلى الانتقال للعمل في الموقع المذكور في الإعلان؟'],
        ['Would you need employer support to obtain a work permit for this role?', 'هل تحتاج إلى مساعدة من صاحب العمل للحصول على تصريح عمل لهذه الوظيفة؟'],
        ['What monthly salary would you expect? Please specify the currency.', 'ما الراتب الشهري الذي تتوقعه؟ يرجى تحديد العملة.']
    ];

    async function request(url, options = {}) {
        let response;
        try { response = await fetch(url, {credentials: 'same-origin', ...options}); }
        catch (_) { throw new Error('The application workspace could not be reached. Please try again.'); }
        const data = response.headers.get('content-type')?.includes('application/json')
            ? await response.json().catch(() => ({})) : {};
        const confirmed = url === '/api/companies' ? Array.isArray(data?.companies) : data?.success === true;
        if (!response.ok || !confirmed) {
            const error = new Error(typeof data?.detail === 'string' ? data.detail : 'The request could not be confirmed. Please try again.');
            error.status = response.status;
            throw error;
        }
        return data;
    }

    function mount(root) {
        let disposed = false, sequence = 0, pages = [], selectedPage = null, selectedOffset = 0, noticeTimer = null;
        const isSuperAdmin = window.currentUser?.user_type === 'super_admin';
        let arabicReview = false;
        let selectedCompanyId = window.currentUser?.company?.company_id || window.currentUser?.company?.id || '';
        root.classList.add('recruiter-workspace', 'job-applications-view');
        root.innerHTML = '<header class="workspace-header"><div><h2>Job Applications</h2><p class="workspace-muted">Create a role page and review applications in one place.</p></div><button type="button" data-create class="workspace-button is-primary"><i class="fas fa-plus" aria-hidden="true"></i>Create job page</button></header><div data-notice role="status" aria-live="polite"></div><div data-content class="workspace-table-region"></div>';
        const content = root.querySelector('[data-content]');
        const alive = id => !disposed && root.isConnected && id === sequence;
        const pageAddress = url => !isSuperAdmin || !selectedCompanyId || url === '/api/companies' ? url
            : url + (url.includes('?') ? '&' : '?') + 'company_id=' + encodeURIComponent(selectedCompanyId);
        const scopedRequest = (url, options) => request(pageAddress(url), options);
        const createButton = root.querySelector('[data-create]');

        if (isSuperAdmin) {
            const label = document.createElement('label');
            label.className = 'job-company-picker';
            label.innerHTML = '<span>Company workspace</span>';
            const picker = document.createElement('select');
            picker.setAttribute('aria-label', 'Company workspace for job applications');
            picker.append(new Option('Loading companies…', ''));
            label.append(picker);
            root.querySelector('.workspace-header').insertBefore(label, createButton);
            createButton.disabled = true;
            picker.addEventListener('change', () => {
                selectedCompanyId = picker.value;
                createButton.disabled = !selectedCompanyId;
                selectedPage = null;
                pages = [];
                if (selectedCompanyId) loadPages();
                else showCompanyPrompt();
            });
            loadCompanies(picker);
        }

        async function loadCompanies(picker) {
            picker.disabled = true;
            content.setAttribute('aria-busy', 'true');
            content.innerHTML = '<div class="workspace-loading" role="status">Loading companies...</div>';
            try {
                const data = await request('/api/companies');
                if (disposed || !root.isConnected) return;
                picker.replaceChildren(new Option('Choose a company', ''));
                data.companies.forEach(company => picker.add(new Option(
                    company.company_name + (company.is_active ? '' : ' (inactive)'), String(company.id))));
                const available = new Set(data.companies.map(company => String(company.id)));
                if (!available.has(String(selectedCompanyId))) selectedCompanyId = data.companies.length === 1 ? String(data.companies[0].id) : '';
                picker.value = String(selectedCompanyId || '');
                picker.disabled = false;
                createButton.disabled = !selectedCompanyId;
                if (selectedCompanyId) loadPages();
                else showCompanyPrompt();
            } catch (error) {
                if (!disposed && root.isConnected) {
                    picker.replaceChildren(new Option('Companies unavailable', ''));
                    content.setAttribute('aria-busy', 'false');
                    content.innerHTML = '<div class="workspace-empty is-error" role="alert"><h3>Company list unavailable</h3><p>' + esc(error.message) + '</p><button type="button" data-retry class="workspace-button">Try again</button></div>';
                    content.querySelector('[data-retry]').onclick = () => loadCompanies(picker);
                }
            }
        }

        function showCompanyPrompt() {
            sequence++;
            content.setAttribute('aria-busy', 'false');
            content.innerHTML = '<div class="workspace-empty"><span class="workspace-empty-icon"><i class="fas fa-building" aria-hidden="true"></i></span><h3>Choose a company</h3><p>Select a company workspace above to manage its job pages and applicants.</p></div>';
        }

        function notify(message, kind = 'success') {
            const notice = root.querySelector('[data-notice]');
            if (disposed || !notice?.isConnected) return;
            window.clearTimeout(noticeTimer);
            notice.className = 'job-application-notice ' + (kind === 'error' ? 'is-error' : 'is-success');
            notice.textContent = message;
            noticeTimer = window.setTimeout(() => { if (notice.isConnected) { notice.className = 'job-application-notice'; notice.textContent = ''; } }, 5000);
        }

        async function loadPages() {
            selectedPage = null;
            const id = ++sequence;
            content.setAttribute('aria-busy', 'true');
            content.innerHTML = '<div class="workspace-loading" role="status"><i class="fas fa-circle-notch fa-spin" aria-hidden="true"></i>Loading job pages...</div>';
            try {
                const data = await scopedRequest('/api/job-application-pages');
                if (!alive(id)) return;
                if (!Array.isArray(data.pages)) throw new Error('Job pages are temporarily unavailable.');
                pages = data.pages;
                renderPages();
            } catch (error) {
                if (!alive(id)) return;
                content.innerHTML = '<div class="workspace-empty is-error" role="alert"><h3>Job pages unavailable</h3><p>' + esc(error.message) + '</p><button type="button" data-retry class="workspace-button"><i class="fas fa-redo" aria-hidden="true"></i>Retry</button></div>';
                content.querySelector('[data-retry]').onclick = loadPages;
            } finally { if (alive(id)) content.setAttribute('aria-busy', 'false'); }
        }

        function renderPages() {
            selectedPage = null;
            if (!pages.length) {
                content.innerHTML = '<div class="workspace-empty"><span class="workspace-empty-icon"><i class="fas fa-briefcase" aria-hidden="true"></i></span><h3>No job pages yet</h3><p>Create a role page and share its private link with candidates.</p><button type="button" data-empty-create class="workspace-button is-primary"><i class="fas fa-plus" aria-hidden="true"></i>Create job page</button></div>';
                content.querySelector('[data-empty-create]').onclick = () => pageForm();
                return;
            }
            content.innerHTML = '<table class="workspace-table job-pages-table"><thead><tr><th scope="col">Role</th><th scope="col">Status</th><th scope="col">Applications</th><th scope="col">Actions</th></tr></thead><tbody>' +
                pages.map(page => '<tr><td data-label="Role"><strong>' + esc(page.title) + '</strong><div class="workspace-muted">' + esc([page.location, page.employment_type].filter(Boolean).join(' | ') || 'Location not specified') + '</div>' +
                    (page.status === 'published' && page.public_url ? '<button type="button" data-invite="' + Number(page.id) + '" class="workspace-button"><i class="fas fa-copy" aria-hidden="true"></i>Copy bilingual invite</button>' : '') + '</td>' +
                    '<td data-label="Status"><span class="workspace-status ' + (page.status === 'published' ? 'is-active' : '') + '"><span aria-hidden="true"></span>' + esc(page.status) + '</span>' +
                    (Number(page.indexing_pending) ? '<div class="workspace-muted">' + Number(page.indexing_pending).toLocaleString() + (Number(page.indexing_pending) === 1 ? ' CV needs indexing' : ' CVs need indexing') + '</div>' : '') + '</td>' +
                    '<td data-label="Applications"><button type="button" data-applicants="' + Number(page.id) + '" class="job-page-count" aria-label="Review applications for ' + esc(page.title) + '">' + Number(page.applicant_count || 0).toLocaleString() + '</button></td>' +
                    '<td data-label="Actions" class="workspace-row-actions"><button type="button" data-edit="' + Number(page.id) + '" class="workspace-icon-button" aria-label="Edit ' + esc(page.title) + '" title="Edit job page"><i class="fas fa-pen" aria-hidden="true"></i></button>' +
                    (page.status === 'published' ? '<button type="button" data-copy="' + Number(page.id) + '" class="workspace-icon-button" aria-label="Copy application link" title="Copy application link"><i class="fas fa-link" aria-hidden="true"></i></button>' : '') +
                    '<a class="workspace-icon-button" href="' + esc(pageAddress('/job-application-pages/' + Number(page.id) + '/preview')) + '" target="_blank" rel="noopener noreferrer" aria-label="Preview ' + esc(page.title) + ' as a candidate" title="Preview candidate page"><i class="fas fa-external-link-alt" aria-hidden="true"></i></a>' +
                    '<button type="button" data-status="' + Number(page.id) + '" class="workspace-icon-button" aria-label="Change page status" title="' + (page.status === 'published' ? 'Pause applications' : page.status === 'closed' ? 'Reopen as draft' : 'Publish page') + '"><i class="fas ' + (page.status === 'published' ? 'fa-pause' : page.status === 'closed' ? 'fa-rotate-left' : 'fa-globe') + '" aria-hidden="true"></i></button>' +
                    (page.status !== 'published' && !Number(page.applicant_count) ? '<button type="button" data-delete-page="' + Number(page.id) + '" class="workspace-icon-button is-danger" aria-label="Delete empty ' + esc(page.title) + ' page" title="Delete empty page"><i class="fas fa-trash" aria-hidden="true"></i></button>' : '') + '</td></tr>').join('') + '</tbody></table>';
            content.querySelectorAll('[data-edit]').forEach(button => button.onclick = () => pageForm(pages.find(page => Number(page.id) === Number(button.dataset.edit))));
            content.querySelectorAll('[data-applicants]').forEach(button => button.onclick = () => loadApplications(pages.find(page => Number(page.id) === Number(button.dataset.applicants))));
            content.querySelectorAll('[data-status]').forEach(button => button.onclick = () => changePageStatus(pages.find(page => Number(page.id) === Number(button.dataset.status))));
            content.querySelectorAll('[data-copy]').forEach(button => button.onclick = () => copyLink(pages.find(page => Number(page.id) === Number(button.dataset.copy))));
            content.querySelectorAll('[data-invite]').forEach(button => button.onclick = () => copyLink(pages.find(page => Number(page.id) === Number(button.dataset.invite)), true, true));
            content.querySelectorAll('[data-delete-page]').forEach(button => button.onclick = () => deletePage(pages.find(page => Number(page.id) === Number(button.dataset.deletePage))));
            content.querySelectorAll('[data-status]').forEach(button => {
                const page = pages.find(item => Number(item.id) === Number(button.dataset.status));
                if (!page || page.status === 'closed') return;
                const close = document.createElement('button'); close.type = 'button'; close.className = 'workspace-icon-button';
                close.title = 'Close applications and retain applicant records'; close.setAttribute('aria-label', close.title);
                close.innerHTML = '<i class="fas fa-archive" aria-hidden="true"></i>';
                close.onclick = async () => {
                    if (!window.confirm('Close this job page? Existing applications and CVs will be retained.')) return;
                    await changePageStatus(page, 'closed');
                };
                button.parentElement.append(close);
            });
        }

        function pageForm(page = null) {
            const editing = !!page;
            const settings = page?.application_settings || {};
            const arabic = settings.arabic || {};
            const banner = settings.banner || {};
            const pay = settings.pay || {};
            const fields = settings.fields || {};
            const modal = document.createElement('div');
            modal.className = 'workspace-overlay'; modal.dataset.jobPageDialog = 'true';
            modal.innerHTML = '<section class="workspace-dialog job-page-dialog"><header><h3>' + (editing ? 'Edit job page' : 'Create job page') + '</h3><button type="button" data-close class="workspace-icon-button" aria-label="Close dialog" title="Close dialog"><i class="fas fa-times" aria-hidden="true"></i></button></header>' +
                '<form><div class="workspace-dialog-body job-page-form"><label>Job title<input name="title" minlength="2" maxlength="180" required value="' + esc(page?.title || '') + '"></label>' +
                '<div class="job-page-form-grid"><label>Location<input name="location" maxlength="180" placeholder="e.g. Abu Dhabi" value="' + esc(page?.location || '') + '"></label><label>Employment type<input name="employment_type" list="employment-type-options" maxlength="80" value="' + esc(page?.employment_type || 'Full-time') + '"><datalist id="employment-type-options"><option>Full-time</option><option>Part-time</option><option>Contract</option><option>Temporary</option><option>Internship</option><option>Freelance</option><option>Fixed-term</option></datalist></label></div>' +
                '<label>Role description<textarea name="description" rows="8" minlength="20" maxlength="12000" required placeholder="Describe the role, responsibilities and essential qualifications.">' + esc(page?.description || '') + '</textarea></label>' +
                '<section class="job-page-settings"><label class="job-page-check"><input type="checkbox" name="use_arabic"' + (settings.arabic ? ' checked' : '') + '> Add an Arabic version</label>' +
                '<div data-arabic-copy><label>Arabic title<input name="ar_title" lang="ar" dir="rtl" minlength="2" maxlength="180" required value="' + esc(arabic.title || '') + '"></label>' +
                '<label>Arabic description<textarea name="ar_description" lang="ar" dir="rtl" rows="5" minlength="20" maxlength="12000" required>' + esc(arabic.description || '') + '</textarea></label></div></section>' +
                '<section class="job-page-settings"><h4>Job details candidates will see</h4><div class="job-page-form-grid"><label>Work arrangement<select name="work_arrangement"><option value="unspecified">Not specified</option><option value="onsite">On-site</option><option value="hybrid">Hybrid</option><option value="remote">Remote</option></select></label>' +
                '<label>Resume requirement<select name="resume_policy"><option value="either">Upload a CV or provide a link</option><option value="upload">CV upload required</option><option value="link">Resume link required</option></select></label></div>' +
                '<label class="job-page-check"><input name="show_pay" type="checkbox" ' + (pay.show ? 'checked' : '') + '> Show compensation on the job page</label><div data-pay-fields class="job-page-form-grid"><label>Minimum pay<input name="pay_minimum" type="number" min="0" max="999999999.99" step="0.01" value="' + esc(pay.minimum || '') + '"></label><label>Maximum pay<input name="pay_maximum" type="number" min="0" max="999999999.99" step="0.01" value="' + esc(pay.maximum || '') + '"></label><label>Currency<input name="pay_currency" list="pay-currency-options" placeholder="AED" maxlength="3" pattern="[A-Za-z]{3}" value="' + esc(pay.currency || 'AED') + '" required><datalist id="pay-currency-options"><option>AED</option><option>SAR</option><option>QAR</option><option>KWD</option><option>BHD</option><option>OMR</option><option>USD</option><option>INR</option><option>GBP</option><option>EUR</option></datalist></label><label>Pay period<select name="pay_period"><option value="hour">Per hour</option><option value="day">Per day</option><option value="month">Per month</option><option value="year">Per year</option></select></label></div>' +
                '<label>Compensation note (optional)<input name="pay_note" maxlength="160" placeholder="e.g. Depending on experience" value="' + esc(pay.note || '') + '"></label></section>' +
                '<section class="job-page-settings"><h4>Brand the application page</h4><div class="job-page-form-grid"><label>Banner headline<input name="banner_headline" maxlength="160" placeholder="e.g. Build what’s next with us" value="' + esc(banner.headline || '') + '"></label><label>Banner color<input name="banner_color" type="color" value="' + esc(banner.color || '#173b47') + '"></label></div><label>Banner image link (optional)<input name="banner_image_url" type="url" pattern="https://.+" maxlength="2048" placeholder="https://…" value="' + esc(banner.image_url || '') + '"></label><p class="workspace-muted">Use a publicly accessible HTTPS image link.</p></section>' +
                '<fieldset class="job-page-settings job-page-field-options"><legend>Candidate information to collect</legend><div class="job-page-option-grid">' +
                '<label class="job-page-check"><input name="field_phone" type="checkbox" ' + (fields.phone !== false ? 'checked' : '') + '> Phone</label><label class="job-page-check"><input name="field_location" type="checkbox" ' + (fields.location !== false ? 'checked' : '') + '> Current location</label><label class="job-page-check"><input name="field_experience" type="checkbox" ' + (fields.experience !== false ? 'checked' : '') + '> Years of experience</label><label class="job-page-check"><input name="field_linkedin" type="checkbox" ' + (fields.linkedin !== false ? 'checked' : '') + '> LinkedIn profile</label><label class="job-page-check"><input name="field_portfolio" type="checkbox" ' + (fields.portfolio === true ? 'checked' : '') + '> Portfolio link</label></div></fieldset>' +
                '<section class="job-question-editor" aria-describedby="job-question-help"><div class="job-question-toolbar"><div><strong>Application questions</strong><span class="workspace-muted">Optional · up to six</span></div><button type="button" data-generate-questions class="workspace-button"><i class="fas fa-wand-magic-sparkles" aria-hidden="true"></i>Draft with AI</button></div>' +
                '<p id="job-question-help" class="workspace-muted">Questions stay optional for candidates. AI drafts use this role and your company’s other job pages; review them before use.</p>' +
                    '<label>Gulf screening questions<select data-gulf-question><option value="">Add bilingual question</option></select></label>' +
                    '<p class="workspace-muted">Candidates can switch between English and Arabic. Edited questions appear exactly as written.</p><div data-question-list class="job-question-list"></div>' +
                '<div class="job-question-footer"><button type="button" data-add-question class="workspace-button"><i class="fas fa-plus" aria-hidden="true"></i>Add question</button><span data-question-count class="workspace-muted" aria-live="polite">0 of 6</span></div></section>' +
                '<label data-arabic-review class="job-page-check"><input name="ar_reviewed" type="checkbox" required> I reviewed both versions, including pay, job terms and questions.</label>' +
                '<p class="workspace-muted">Applicants provide their contact details and CV. Applications are not automatically scored.</p><p data-error role="alert" class="workspace-inline-error hidden"></p></div>' +
                '<footer><button type="button" data-close class="workspace-button">Cancel</button><button type="submit" class="workspace-button is-primary"><i class="fas fa-check" aria-hidden="true"></i>' + (editing ? 'Save changes' : 'Save draft') + '</button></footer></form></section>';
            document.body.append(modal);
            window.bindScheduleDialog?.(modal, editing ? 'Edit job page' : 'Create job page');
            const form = modal.querySelector('form');
            form.elements.work_arrangement.value = settings.work_arrangement || 'unspecified';
            form.elements.resume_policy.value = settings.resume_policy || 'either';
            form.elements.pay_period.value = pay.period || 'month';
            const clearPayValidity = () => {
                form.elements.pay_note.setCustomValidity('');
                form.elements.pay_maximum.setCustomValidity('');
            };
            ['pay_note', 'pay_minimum', 'pay_maximum'].forEach(name => form.elements[name].addEventListener('input', clearPayValidity));
            form.elements.show_pay.addEventListener('change', () => {
                clearPayValidity();
                modal.querySelector('[data-pay-fields]').hidden = !form.elements.show_pay.checked;
            });
            modal.querySelector('[data-pay-fields]').hidden = !form.elements.show_pay.checked;
            const questionList = modal.querySelector('[data-question-list]');
            const addQuestion = modal.querySelector('[data-add-question]');
            const questionCount = modal.querySelector('[data-question-count]');
            let questionValues = Array.isArray(page?.custom_questions) ? page.custom_questions.slice() : [];
            const translations = new Map(Object.entries(arabic.questions || {}));
            const sourceKey = value => value.trim().replace(/\s+/g, ' ');
            function refreshArabic() {
                const enabled = form.elements.use_arabic.checked;
                modal.querySelector('[data-arabic-copy]').hidden = !enabled;
                modal.querySelector('[data-arabic-review]').style.display = enabled ? '' : 'none';
                for (const key of ['ar_title', 'ar_description', 'ar_reviewed']) form.elements[key].disabled = !enabled;
                form.elements.ar_reviewed.checked = false;
            }
            refreshArabic();
            form.elements.use_arabic.addEventListener('change', () => {
                refreshArabic();
                renderQuestionFields();
            });
            form.addEventListener('input', event => {
                if (event.target !== form.elements.ar_reviewed) form.elements.ar_reviewed.checked = false;
            });
            const gulfPicker = modal.querySelector('[data-gulf-question]');
            const topics = ['Availability & notice', 'Relocation', 'Work permit support', 'Expected salary'];
            gulfQuestions.forEach((_, index) => gulfPicker.add(new Option(topics[index], String(index))));
            function refreshGulfPicker() {
                const current = new Set(questionValues.map(value => value.trim().replace(/\s+/g, ' ').toLowerCase()));
                gulfPicker.disabled = questionValues.length >= 6;
                gulfQuestions.forEach((pair, index) => {
                    gulfPicker.options[index + 1].disabled = pair.some(value => current.has(value.toLowerCase()));
                });
            }
            gulfPicker.onchange = () => {
                const option = gulfPicker.selectedOptions[0];
                if (!option?.value || option.disabled || gulfPicker.disabled) return;
                questionValues.push(gulfQuestions[Number(option.value)][0]);
                gulfPicker.value = '';
                renderQuestionFields(questionValues.length - 1);
            };
            form.elements.title.addEventListener('input', () => form.elements.title.setCustomValidity(''));
            form.elements.description.addEventListener('input', () => form.elements.description.setCustomValidity(''));

            function renderQuestionFields(focusIndex = null) {
                form.elements.ar_reviewed.checked = false;
                questionList.innerHTML = questionValues.map((question, index) => '<div class="job-question-row"><label for="job-question-' + index + '"><span>Question ' + (index + 1) + '</span><textarea dir="auto" id="job-question-' + index + '" rows="2" maxlength="180" required data-question-index="' + index + '">' + esc(question) + '</textarea><span class="job-question-length" data-question-length="' + index + '">' + esc(String(question).length) + '/180</span></label><button type="button" data-remove-question="' + index + '" class="workspace-icon-button is-danger" aria-label="Remove question ' + (index + 1) + '" title="Remove question"><i class="fas fa-trash" aria-hidden="true"></i></button></div>').join('');
                if (form.elements.use_arabic.checked) {
                    questionList.querySelectorAll('[data-question-index]').forEach((input, index) => {
                        const label = document.createElement('label');
                        label.textContent = 'Arabic question ' + (index + 1) + ' (optional)';
                        const translated = document.createElement('textarea');
                        translated.lang = 'ar'; translated.dir = 'rtl'; translated.maxLength = 180; translated.rows = 2;
                        translated.dataset.arQuestion = String(index);
                        const sync = () => { translated.value = translations.get(sourceKey(input.value)) || ''; };
                        sync();
                        input.addEventListener('input', sync);
                        translated.addEventListener('input', () => translations.set(sourceKey(input.value), translated.value));
                        label.append(translated);
                        label.style.gridColumn = '1';
                        input.closest('.job-question-row').append(label);
                    });
                }
                questionCount.textContent = questionValues.length + ' of 6';
                addQuestion.disabled = questionValues.length >= 6;
                refreshGulfPicker();
                if (focusIndex !== null) questionList.querySelector('[data-question-index="' + focusIndex + '"]')?.focus();
            }

            function validateQuestionFields() {
                const inputs = [...questionList.querySelectorAll('[data-question-index]')];
                const seen = new Set();
                let valid = true;
                inputs.forEach(input => {
                    input.setCustomValidity('');
                    const normalized = input.value.trim().replace(/\s+/g, ' ').toLowerCase();
                    if (!normalized) input.setCustomValidity('Enter a question or remove this row.');
                    else if (seen.has(normalized)) input.setCustomValidity('Remove this duplicate question.');
                    else seen.add(normalized);
                    if (!input.checkValidity()) valid = false;
                });
                return valid;
            }

            function closeForm() {
                if (form.dataset.submitting === 'true') return;
                document.querySelectorAll('[data-question-preview]').forEach(preview => preview.remove());
                modal.remove();
            }

            modal.querySelectorAll('[data-close]').forEach(button => button.onclick = closeForm);
            questionList.addEventListener('input', event => {
                const input = event.target.closest('[data-question-index]');
                if (!input) return;
                const index = Number(input.dataset.questionIndex);
                questionValues[index] = input.value;
                refreshGulfPicker();
                const length = questionList.querySelector('[data-question-length="' + index + '"]');
                if (length) length.textContent = input.value.length + '/180';
                input.setCustomValidity('');
            });
            questionList.addEventListener('click', event => {
                const button = event.target.closest('[data-remove-question]');
                if (!button) return;
                questionValues.splice(Number(button.dataset.removeQuestion), 1);
                renderQuestionFields(Math.min(Number(button.dataset.removeQuestion), questionValues.length - 1));
            });
            addQuestion.addEventListener('click', () => {
                if (questionValues.length >= 6) return;
                questionValues.push('');
                renderQuestionFields(questionValues.length - 1);
            });
            renderQuestionFields();

            async function openQuestionPreview() {
                const title = form.elements.title.value.trim();
                const description = form.elements.description.value.trim();
                if (title.length < 2 || description.length < 20) {
                    form.elements.title.setCustomValidity(title.length < 2 ? 'Enter a job title before drafting questions.' : '');
                    form.elements.description.setCustomValidity(description.length < 20 ? 'Add at least 20 characters of role detail before drafting questions.' : '');
                    form.reportValidity();
                    return;
                }
                form.elements.title.setCustomValidity('');
                form.elements.description.setCustomValidity('');
                const preview = document.createElement('div');
                preview.className = 'workspace-overlay'; preview.dataset.questionPreview = 'true';
                preview.innerHTML = '<section class="workspace-dialog job-question-preview"><header><h3>Review AI question suggestions</h3><button type="button" data-preview-close class="workspace-icon-button" aria-label="Close suggestions" title="Close"><i class="fas fa-times" aria-hidden="true"></i></button></header>' +
                    '<div class="workspace-dialog-body"><p class="job-question-preview-note">Suggestions for <strong data-preview-company>your company</strong>. Review and edit each question before using it. Nothing is saved until you save the job page.</p><div data-preview-state class="job-question-preview-state" role="status" aria-live="polite"><i class="fas fa-circle-notch fa-spin" aria-hidden="true"></i>Preparing role-specific suggestions…</div><div data-preview-questions class="job-question-preview-list"></div><p data-preview-error class="workspace-inline-error hidden" role="alert"></p></div>' +
                    '<footer><span data-preview-count class="workspace-muted">0 of 6 selected</span><button type="button" data-preview-close class="workspace-button">Cancel</button><button type="button" data-replace-questions class="workspace-button" hidden>Replace current</button><button type="button" data-use-questions class="workspace-button is-primary" disabled>Use selected questions</button></footer></section>';
                document.body.append(preview);
                window.bindScheduleDialog?.(preview, 'Review AI question suggestions');
                preview.querySelectorAll('[data-preview-close]').forEach(button => button.onclick = () => preview.remove());
                const state = preview.querySelector('[data-preview-state]');
                const suggestionsHost = preview.querySelector('[data-preview-questions]');
                const apply = preview.querySelector('[data-use-questions]');
                const replace = preview.querySelector('[data-replace-questions]');
                const selectedCount = preview.querySelector('[data-preview-count]');
                let suggestions = [];
                replace.hidden = questionValues.length === 0;
                if (questionValues.length) apply.textContent = 'Add to current';
                function updateDraftCount() {
                    const selected = suggestions.filter(item => item.selected).length;
                    selectedCount.textContent = selected + ' of 6 selected';
                    apply.disabled = selected < 1 || selected > 6;
                }
                function renderSuggestions(focusIndex = null) {
                    suggestionsHost.replaceChildren();
                    suggestions.forEach((item, index) => {
                        const row = document.createElement('div'); row.className = 'job-question-preview-row';
                        const label = document.createElement('label'); label.className = 'job-question-preview-select';
                        const checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.checked = item.selected;
                        checkbox.setAttribute('aria-label', 'Include question ' + (index + 1));
                        checkbox.addEventListener('change', () => { item.selected = checkbox.checked; updateDraftCount(); });
                        label.append(checkbox, document.createTextNode('Use'));
                        const editor = document.createElement('div'); editor.className = 'job-question-preview-edit';
                        const caption = document.createElement('label'); caption.textContent = 'Question ' + (index + 1);
                        const textarea = document.createElement('textarea'); textarea.maxLength = 180; textarea.rows = 2;
                        textarea.value = item.question; textarea.setAttribute('aria-label', 'Edit question ' + (index + 1));
                        textarea.addEventListener('input', () => { item.question = textarea.value; });
                        const length = document.createElement('span'); length.className = 'job-question-length'; length.textContent = item.question.length + '/180';
                        textarea.addEventListener('input', () => { length.textContent = textarea.value.length + '/180'; });
                        editor.append(caption, textarea, length);
                        const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'workspace-icon-button is-danger';
                        remove.setAttribute('aria-label', 'Remove suggestion ' + (index + 1)); remove.title = 'Remove suggestion';
                        remove.innerHTML = '<i class="fas fa-trash" aria-hidden="true"></i>';
                        remove.addEventListener('click', () => { suggestions.splice(index, 1); renderSuggestions(); });
                        row.append(label, editor, remove); suggestionsHost.append(row);
                    });
                    let add = preview.querySelector('[data-add-draft-question]');
                    if (!add) {
                        add = document.createElement('button'); add.type = 'button'; add.dataset.addDraftQuestion = 'true';
                        add.className = 'workspace-button'; add.innerHTML = '<i class="fas fa-plus" aria-hidden="true"></i>Add a question';
                        suggestionsHost.after(add);
                        add.addEventListener('click', () => {
                            if (suggestions.length >= 6) return;
                            suggestions.push({question:'', selected:true});
                            renderSuggestions(suggestions.length - 1);
                        });
                    }
                    add.disabled = suggestions.length >= 6;
                    if (focusIndex !== null) suggestionsHost.querySelectorAll('textarea')[focusIndex]?.focus();
                    updateDraftCount();
                }
                function applyDraft(replaceCurrent) {
                    const chosen = suggestions.filter(item => item.selected).map(item => item.question.trim().replace(/\s+/g, ' '));
                    const combined = replaceCurrent ? chosen : [...questionValues, ...chosen];
                    const seen = new Set();
                    const problem = combined.find(question => {
                        const key = question.toLowerCase();
                        if (!question || question.length > 180 || seen.has(key)) return true;
                        seen.add(key); return false;
                    });
                    if (!chosen.length || problem !== undefined) {
                        const box = preview.querySelector('[data-preview-error]');
                        box.textContent = !chosen.length ? 'Select at least one question to continue.' : 'Fix blank or duplicate questions before continuing.';
                        box.classList.remove('hidden');
                        return;
                    }
                    if (combined.length > 6) {
                        const box = preview.querySelector('[data-preview-error]');
                        box.textContent = 'There is room for ' + (replaceCurrent ? 6 : Math.max(0, 6 - questionValues.length)) + ' more question(s). Remove or unselect suggestions, or replace the current questions.';
                        box.classList.remove('hidden');
                        return;
                    }
                    questionValues = combined;
                    renderQuestionFields();
                    preview.remove();
                }
                apply.addEventListener('click', () => applyDraft(false));
                replace.addEventListener('click', () => applyDraft(true));
                const body = {title, description, location:form.elements.location.value,
                    employment_type:form.elements.employment_type.value,
                    ...(editing ? {page_id:Number(page.id)} : {}),
                    ...(isSuperAdmin ? {company_id:Number(selectedCompanyId)} : {})};
                try {
                    const data = await scopedRequest('/api/job-application-pages/generate-questions', {
                        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)
                    });
                    if (!preview.isConnected) return;
                    if (!Array.isArray(data.questions) || !data.questions.length) throw new Error('No question suggestions were returned.');
                    preview.querySelector('[data-preview-company]').textContent = data.company_name || 'your company';
                    suggestions = data.questions.slice(0, 6).map(question => ({question:String(question), selected:true}));
                    state.textContent = 'Review the suggestions. You can edit, remove, or add questions.';
                    renderSuggestions();
                } catch (error) {
                    if (!preview.isConnected) return;
                    state.textContent = 'Suggestions could not be prepared.';
                    const box = preview.querySelector('[data-preview-error]');
                    box.textContent = error.message; box.classList.remove('hidden');
                }
            }
            modal.querySelector('[data-generate-questions]').addEventListener('click', openQuestionPreview);
            form.addEventListener('submit', async event => {
                event.preventDefault();
                if (form.dataset.submitting === 'true') return;
                form.elements.title.setCustomValidity(form.elements.title.value.trim().length < 2 ? 'Enter a job title with at least two characters.' : '');
                form.elements.description.setCustomValidity(form.elements.description.value.trim().length < 20 ? 'Add at least 20 characters of role detail.' : '');
                form.elements.pay_note.setCustomValidity('');
                form.elements.pay_maximum.setCustomValidity('');
                if (!validateQuestionFields()) {
                    questionList.querySelector(':invalid')?.reportValidity();
                    return;
                }
                if (!form.reportValidity()) return;
                const submit = form.querySelector('[type="submit"]');
                submit.disabled = true; submit.innerHTML = '<i class="fas fa-circle-notch fa-spin" aria-hidden="true"></i>Saving...';
                const questions = questionValues.map(value => value.trim().replace(/\s+/g, ' '));
                const minimum = form.elements.pay_minimum.value.trim();
                const maximum = form.elements.pay_maximum.value.trim();
                if (form.elements.show_pay.checked && !minimum && !maximum && !form.elements.pay_note.value.trim()) {
                    form.elements.pay_note.setCustomValidity('Enter a pay range or compensation note to show pay.');
                    form.reportValidity(); submit.disabled = false;
                    submit.innerHTML = '<i class="fas fa-check" aria-hidden="true"></i>' + (editing ? 'Save changes' : 'Save draft');
                    return;
                }
                form.elements.pay_note.setCustomValidity('');
                if (minimum && maximum && Number(minimum) > Number(maximum)) {
                    form.elements.pay_maximum.setCustomValidity('Maximum pay must be at least the minimum pay.');
                    form.reportValidity(); submit.disabled = false;
                    submit.innerHTML = '<i class="fas fa-check" aria-hidden="true"></i>' + (editing ? 'Save changes' : 'Save draft');
                    return;
                }
                form.elements.pay_maximum.setCustomValidity('');
                const applicationSettings = {
                    banner:{headline:form.elements.banner_headline.value,image_url:form.elements.banner_image_url.value,color:form.elements.banner_color.value},
                    work_arrangement:form.elements.work_arrangement.value,
                    resume_policy:form.elements.resume_policy.value,
                    pay:{show:form.elements.show_pay.checked,minimum,maximum,currency:form.elements.pay_currency.value,
                        period:form.elements.pay_period.value,note:form.elements.pay_note.value},
                    fields:{phone:form.elements.field_phone.checked,location:form.elements.field_location.checked,
                        experience:form.elements.field_experience.checked,linkedin:form.elements.field_linkedin.checked,
                        portfolio:form.elements.field_portfolio.checked}
                };
                if (form.elements.use_arabic.checked) {
                    applicationSettings.arabic = {
                        title: form.elements.ar_title.value, description: form.elements.ar_description.value,
                        reviewed: form.elements.ar_reviewed.checked,
                        questions: Object.fromEntries(questions.filter(q => translations.get(q)?.trim()).map(q => [q, translations.get(q).trim()]))
                    };
                }
                const payload = {title:form.elements.title.value, location:form.elements.location.value,
                    employment_type:form.elements.employment_type.value, description:form.elements.description.value,
                    custom_questions:questions, application_settings:applicationSettings,
                    ...(isSuperAdmin ? {company_id:Number(selectedCompanyId)} : {}),
                    ...(editing ? {version:page.version} : {status:'draft'})};
                form.dataset.submitting = 'true';
                form.setAttribute('aria-busy', 'true');
                modal.querySelectorAll('[data-close]').forEach(button => { button.disabled = true; });
                try {
                    await scopedRequest(editing ? '/api/job-application-pages/' + Number(page.id) : '/api/job-application-pages',
                        {method:editing ? 'PUT' : 'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
                    delete form.dataset.submitting;
                    closeForm(); notify(editing ? 'Job page updated.' : 'Draft saved. Publish it when it is ready.'); await loadPages();
                } catch (error) {
                    const message = modal.querySelector('[data-error]'); message.textContent = error.message; message.classList.remove('hidden');
                    message.tabIndex = -1; message.focus();
                    delete form.dataset.submitting;
                    form.removeAttribute('aria-busy');
                    modal.querySelectorAll('[data-close]').forEach(button => { button.disabled = false; });
                    submit.disabled = false; submit.innerHTML = '<i class="fas fa-check" aria-hidden="true"></i>' + (editing ? 'Save changes' : 'Save draft');
                }
            });
        }

        async function changePageStatus(page, explicitStatus) {
            if (!page) return;
            const status = explicitStatus || (page.status === 'published' ? 'paused' : page.status === 'closed' ? 'draft' : 'published');
            try {
                const data = await scopedRequest('/api/job-application-pages/' + Number(page.id) + '/status',
                    {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({status,version:page.version})});
                notify(status === 'published' ? 'Application page published.' : status === 'paused' ? 'Applications paused; existing records are retained.' : status === 'closed' ? 'Applications closed; existing records are retained.' : 'Page reopened as a draft.');
                await loadPages();
                if (data.page?.public_url) await copyLink(pages.find(item => Number(item.id) === Number(page.id)), false);
            } catch (error) { notify(error.message, 'error'); }
        }

        async function deletePage(page) {
            if (!page || !window.confirm('Delete this empty job page? A page with candidate applications cannot be deleted.')) return;
            try {
                await scopedRequest('/api/job-application-pages/' + Number(page.id), {method:'DELETE',
                    headers:{'Content-Type':'application/json'}, body:JSON.stringify({version:page.version})});
                notify('Empty job page deleted. The audit record is retained.'); await loadPages();
            } catch (error) { notify(error.message, 'error'); }
        }

        async function copyLink(page, showNotice = true, bilingual = false) {
            if (!page?.public_url || page.status !== 'published') return;
            const link = location.origin + page.public_url;
            const role = [page.title, page.location].filter(Boolean).join(' | ').replace(/\s+/g, ' ');
            const arTitle = page.application_settings?.arabic?.title;
            const text = bilingual ? [role, '', 'Apply in English:', link + '?lang=en', '', ...(arTitle ? [arTitle] : []), 'للتقديم بالعربية:', link + '?lang=ar'].join('\n') : link;
            let copied = false;
            try { await navigator.clipboard.writeText(text); copied = true; }
            catch (_) {
                const input = document.createElement('textarea'); input.value = text; input.setAttribute('readonly','');
                input.className = 'job-copy-fallback'; document.body.append(input); input.select();
                try { copied = document.execCommand?.('copy'); } catch (_) { copied = false; }
                finally { input.remove(); }
            }
            if (showNotice && copied) notify(bilingual ? 'English and Arabic invitation copied.' : 'Application link copied.');
            if (showNotice && !copied) notify('Allow clipboard access and try again.', 'error');
        }

        async function loadApplications(page, offset = 0) {
            if (!page) return;
            selectedPage = page;
            const pageOffset = Math.max(0, Number(offset) || 0);
            const id = ++sequence;
            content.setAttribute('aria-busy','true');
            content.innerHTML = '<div class="workspace-loading" role="status"><i class="fas fa-circle-notch fa-spin" aria-hidden="true"></i>Loading applications...</div>';
            try {
                const data = await scopedRequest('/api/job-application-pages/' + Number(page.id) + '/applications?limit=50&offset=' + pageOffset);
                if (!alive(id) || selectedPage !== page) return;
                renderApplications(page, data.applications, data.total, pageOffset, data.booking_pilot);
            } catch (error) {
                if (alive(id)) {
                    content.innerHTML = '<div class="workspace-empty is-error" role="alert"><h3>Applications unavailable</h3><p>' + esc(error.message) + '</p><button type="button" data-retry class="workspace-button">Try again</button> <button type="button" data-back class="workspace-button">Back to job pages</button></div>';
                    content.querySelector('[data-retry]').onclick = () => loadApplications(page, pageOffset);
                    content.querySelector('[data-back]').onclick = loadPages;
                }
            } finally { if (alive(id)) content.setAttribute('aria-busy','false'); }
        }

        function renderApplications(page, applications, total, offset, bookingPilot) {
            selectedOffset = offset;
            content.innerHTML = '<div class="job-applications-heading"><button type="button" data-back class="workspace-button"><i class="fas fa-arrow-left" aria-hidden="true"></i>Job pages</button><div><h3>' + esc(page.title) + '</h3><p class="workspace-muted">' + Number(total).toLocaleString() + ' applications</p></div><a class="workspace-button" href="' + esc(pageAddress('/api/job-application-pages/' + Number(page.id) + '/applications.csv')) + '"><i class="fas fa-download" aria-hidden="true"></i>Export CSV</a></div>' +
                (applications.length ? '<table class="workspace-table job-candidates-table"><thead><tr><th scope="col">Candidate</th><th scope="col">Experience</th><th scope="col">CV</th><th scope="col">Interview</th><th scope="col">Status</th><th scope="col">Received</th><th scope="col">Actions</th></tr></thead><tbody>' + applications.map(row => {
                    const answerRows = Object.entries(row.answers || {}).map(([key, answer]) => '<div><strong>' +
                        esc(row.answer_questions?.[key] || 'Question ' + (Number(key) + 1)) + '</strong><div>' + esc(answer) + '</div></div>').join('');
                    const received = row.created_at ? new Date(row.created_at).toLocaleDateString() : 'Unavailable';
                    const cvMarkup = row.resume_upload_id
                        ? '<a class="workspace-icon-button" href="/api/resume-library/' + Number(row.resume_upload_id) + '/document" target="_blank" rel="noopener noreferrer" aria-label="Open uploaded CV for ' + esc(row.candidate_name) + '" title="Open uploaded CV"><i class="fas fa-file-alt" aria-hidden="true"></i></a><div class="workspace-muted">' + (row.vector_indexed ? 'Uploaded and searchable' : 'Uploaded; not searchable') + '</div>'
                        : row.resume_url ? '<span class="workspace-muted">External resume link · file not uploaded</span>' : '<span class="workspace-muted">No resume provided</span>';
                    const resumeLink = row.resume_url ? '<div><a href="' + esc(row.resume_url) + '" target="_blank" rel="noopener noreferrer">Open resume link</a></div>' : '';
                    const portfolioLink = row.portfolio_url ? '<div><a href="' + esc(row.portfolio_url) + '" target="_blank" rel="noopener noreferrer">Portfolio</a></div>' : '';
                    return '<tr><td data-label="Candidate"><strong>' + esc(row.candidate_name) + '</strong><div><a href="mailto:' + esc(row.normalized_email) + '">' + esc(row.normalized_email) + '</a></div>' +
                        (row.phone ? '<div class="workspace-muted">' + esc(row.phone) + '</div>' : '') + (row.location ? '<div class="workspace-muted">' + esc(row.location) + '</div>' : '') +
                        (row.linkedin_url ? '<a href="' + esc(row.linkedin_url) + '" target="_blank" rel="noopener noreferrer">LinkedIn</a>' : '') + resumeLink + portfolioLink + (answerRows ? '<details class="job-answers"><summary>Application answers</summary>' + answerRows + '</details>' : '') + '</td>' +
                        '<td data-label="Experience">' + (row.years_experience == null ? 'Not provided' : esc(row.years_experience) + ' years') + '</td>' +
                        '<td data-label="CV">' + cvMarkup + '</td>' +
                        '<td data-label="Interview">' + (row.interview_id ? '<span class="workspace-status ' + (row.interview_status === 'scheduled' ? 'is-active' : '') + '">' + esc(row.interview_status) + '</span><div class="workspace-muted">' + esc(row.interview_date || '') + (row.interview_time ? ' · ' + esc(String(row.interview_time).slice(0,5)) : '') + '</div>' : '<span class="workspace-muted">Not scheduled</span>') + '</td>' +
                        '<td data-label="Status"><select data-application-status="' + Number(row.id) + '" data-version="' + Number(row.version) + '" aria-label="Status for ' + esc(row.candidate_name) + '">' + statuses.map(status => '<option value="' + status + '" ' + (row.status === status ? 'selected' : '') + '>' + status.replace(/^./, value => value.toUpperCase()) + '</option>').join('') + '</select></td>' +
                        '<td data-label="Received"><time datetime="' + esc(row.created_at) + '">' + esc(received) + '</time></td>' +
                        '<td data-label="Actions" class="workspace-row-actions"><button type="button" data-email-applicant="' + Number(row.id) + '" class="workspace-icon-button" aria-label="Compose email to ' + esc(row.candidate_name) + '" title="Compose email"><i class="fas fa-envelope" aria-hidden="true"></i></button>' +
                        '<button type="button" data-schedule-applicant="' + Number(row.id) + '" class="workspace-icon-button" aria-label="Schedule interview with ' + esc(row.candidate_name) + '" title="Schedule interview"><i class="fas fa-calendar-plus" aria-hidden="true"></i></button></td></tr>';
                }).join('') + '</tbody></table>' : '<div class="workspace-empty"><span class="workspace-empty-icon"><i class="fas fa-inbox" aria-hidden="true"></i></span><h3>No applications yet</h3><p>Share the published application link to receive candidates for this role.</p></div>');
            if (applications.length) {
                const footer = document.createElement('footer'); footer.className = 'workspace-pagination';
                footer.innerHTML = '<span class="workspace-muted">Showing ' + (offset + 1).toLocaleString() + '–' + Math.min(total, offset + applications.length).toLocaleString() + ' of ' + Number(total).toLocaleString() + '</span><div class="workspace-page-controls"><button type="button" data-prev class="workspace-icon-button" aria-label="Previous applications" title="Previous page"><i class="fas fa-chevron-left" aria-hidden="true"></i></button><button type="button" data-next class="workspace-icon-button" aria-label="Next applications" title="Next page"><i class="fas fa-chevron-right" aria-hidden="true"></i></button></div>';
                footer.querySelector('[data-prev]').disabled = offset === 0;
                footer.querySelector('[data-next]').disabled = offset + applications.length >= total;
                footer.querySelector('[data-prev]').onclick = () => loadApplications(page, Math.max(0, offset - 50));
                footer.querySelector('[data-next]').onclick = () => loadApplications(page, offset + applications.length);
                content.append(footer);
            }
            const heading = content.querySelector('.job-applications-heading');
            heading.style.flexWrap = 'wrap';
            if (isSuperAdmin || window.currentUser?.user_type === 'tenant_admin') {
                const onboarding = document.createElement('a');
                onboarding.className = 'workspace-button';
                onboarding.href = pageAddress('/api/job-application-pages/' + Number(page.id) + '/applications.csv?onboarding=true');
                onboarding.textContent = 'Hires CSV';
                heading.append(onboarding);
            }
            const toggle = document.createElement('button');
            toggle.className = 'workspace-button';
            toggle.type = 'button';
            toggle.dataset.reviewLanguage = 'true';
            heading.append(toggle);
            const labels = {
                'Job pages':'صفحات الوظائف', 'Export CSV':'تصدير CSV', 'Hires CSV':'المعيّنون CSV',
                Candidate:'المرشح', Experience:'الخبرة', CV:'السيرة الذاتية', Interview:'المقابلة',
                Status:'الحالة', Received:'مستلم', Actions:'الإجراءات', Reviewing:'قيد المراجعة',
                Shortlisted:'القائمة المختصرة', Rejected:'مرفوض', Hired:'تم التعيين', Withdrawn:'منسحب',
                'Application answers':'إجابات الطلب', 'Uploaded and searchable':'تم الرفع والفهرسة',
                'Uploaded; not searchable':'غير مفهرس', 'No resume provided':'لا توجد سيرة ذاتية',
                'External resume link · file not uploaded':'رابط خارجي للسيرة الذاتية',
                'Not scheduled':'غير مجدولة', 'Not provided':'غير متاح', scheduled:'مجدولة',
                completed:'مكتملة', cancelled:'ملغاة', 'Open resume link':'فتح السيرة الذاتية', Portfolio:'معرض الأعمال'
            };
            // Update UI copy only. Do not replace live status controls or translate candidate text.
            const nodes = [];
            content.querySelectorAll('.job-applications-heading .workspace-button,th,select option,summary,td[data-label="CV"] .workspace-muted,td[data-label="Interview"] span,td[data-label="Experience"],td[data-label="Candidate"] a[target]').forEach(element => {
                const node = element.lastChild;
                const original = node?.nodeValue;
                if (original && Object.hasOwn(labels, original)) nodes.push([node, original, labels[original]]);
                else if (original && /^\d+(?:\.\d+)? years$/.test(original)) nodes.push([node, original, original.replace(' years',' سنة')]);
            });
            const columns = [...content.querySelectorAll('td[data-label]')].map(td => [td,td.dataset.label]);
            function reviewLanguage() {
                toggle.textContent = arabicReview ? 'English' : 'العربية';
                toggle.lang = arabicReview ? 'en' : 'ar';
                for (const element of content.children) {
                    element.dir = arabicReview ? 'rtl' : 'ltr';
                    element.lang = arabicReview ? 'ar' : 'en';
                }
                heading.querySelector('h3').textContent = arabicReview && page.application_settings?.arabic?.title || page.title;
                heading.querySelector('p').textContent = Number(total).toLocaleString() + (arabicReview ? ' طلبات' : ' applications');
                nodes.forEach(([node, en, ar]) => { node.nodeValue = arabicReview ? ar : en; });
                columns.forEach(([td,en]) => { td.dataset.label = arabicReview ? labels[en] || en : en; });
            }
            toggle.onclick = () => { arabicReview = !arabicReview; reviewLanguage(); };
            reviewLanguage();
            content.querySelector('[data-back]').onclick = loadPages;
            content.querySelectorAll('[data-email-applicant]').forEach(button => button.addEventListener('click', () => {
                const row = applications.find(item => Number(item.id) === Number(button.dataset.emailApplicant));
                if (!row?.normalized_email) { notify('No valid applicant email is available.', 'error'); return; }
                window.RecruiterOutreach?.open({useSearch:false,candidateName:row.candidate_name,candidateEmail:row.normalized_email,
                    position:page.title,location:page.location || '',jobApplicationId:String(row.id),companyId:String(selectedCompanyId || window.currentUser?.company?.company_id || window.currentUser?.company?.id || '')});
            }));
            content.querySelectorAll('[data-schedule-applicant]').forEach(button => button.addEventListener('click', () => {
                const row = applications.find(item => Number(item.id) === Number(button.dataset.scheduleApplicant));
                if (!row) return;
                window.scheduleInterview?.(row.candidate_name,row.normalized_email || '',
                    {position:page.title,jobApplicationId:String(row.id),jobApplicationPageId:String(page.id),
                        companyId:String(selectedCompanyId || window.currentUser?.company?.company_id || window.currentUser?.company?.id || '')});
            }));
            if (bookingPilot) {
                content.querySelectorAll('[data-application-status]').forEach(select => {
                    const row = applications.find(item => Number(item.id) === Number(select.dataset.applicationStatus));
                    if (!row || row.interview_status === 'scheduled') return;
                    const controls = document.createElement('details');
                    controls.dataset.bookingControls = '';
                    controls.hidden = row.status !== 'shortlisted';
                    controls.innerHTML = '<summary>Self-booking</summary><label>Outlook · 30 min<select><option value="Asia/Dubai">Dubai</option><option value="Asia/Riyadh">Riyadh</option></select></label><button class="workspace-button" type="button">Create 48h link</button><input aria-label="Private link" readonly hidden>';
                    const zone = controls.querySelector('select');
                    if (/riyadh|saudi|ksa|jeddah|dammam|السعودية|الرياض|جدة|الدمام/i.test(page.location || '')) zone.value = 'Asia/Riyadh';
                    const generate = controls.querySelector('button'), link = controls.querySelector('input');
                    generate.onclick = async () => {
                        const version = select.dataset.version;
                        generate.disabled = true;
                        zone.disabled = true;
                        try {
                            const data = await scopedRequest('/api/job-applications/' + Number(row.id) + '/booking-link?zone=' + encodeURIComponent(zone.value), {method:'POST'});
                            if (!controls.isConnected || version !== select.dataset.version) return;
                            link.value = new URL(data.path, location.origin).href;
                            link.hidden = false;
                            link.select();
                            try {
                                await navigator.clipboard.writeText(link.value);
                                notify('Private booking link copied. Previous links are invalid.');
                            } catch (_) { notify('Copy the selected private link. Previous links are invalid.'); }
                        } catch (error) {
                            if (!controls.isConnected || version !== select.dataset.version) return;
                            generate.disabled = false;
                            zone.disabled = false;
                            notify(error.message, 'error');
                        }
                    };
                    select.after(controls);
                });
            }
            content.querySelectorAll('[data-application-status]').forEach(select => select.addEventListener('change', async () => {
                const previous = select.querySelector('option[selected]')?.value || 'received'; select.disabled = true;
                try {
                    const data = await scopedRequest('/api/job-applications/' + Number(select.dataset.applicationStatus) + '/status',
                        {method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({status:select.value,version:Number(select.dataset.version)})});
                    select.dataset.version = data.application.version;
                    const controls = select.nextElementSibling;
                    if (bookingPilot && controls?.matches('[data-booking-controls]')) {
                        controls.hidden = select.value !== 'shortlisted';
                        controls.open = false;
                        const link = controls.querySelector('input');
                        link.value = '';
                        link.hidden = true;
                        controls.querySelectorAll('button,select').forEach(field => field.disabled = false);
                    }
                    [...select.options].forEach(option => option.defaultSelected = option.value === select.value);
                    notify(arabicReview ? 'تم تحديث حالة الطلب.' : 'Application status updated.');
                } catch (error) { select.value = previous; notify(error.message, 'error'); }
                finally { select.disabled = false; }
            }));
        }

        root.querySelector('[data-create]').onclick = () => {
            if (isSuperAdmin && !selectedCompanyId) { notify('Choose a company workspace first.', 'error'); return; }
            pageForm();
        };
        const onInterviewScheduled = event => {
            if (selectedPage && Number(event.detail?.pageId) === Number(selectedPage.id) && root.isConnected) {
                loadApplications(selectedPage, selectedOffset);
            }
        };
        window.addEventListener('job-application-interview-scheduled', onInterviewScheduled);
        if (!isSuperAdmin) loadPages();
        return () => { disposed = true; sequence++; window.removeEventListener('job-application-interview-scheduled', onInterviewScheduled); document.querySelectorAll('[data-job-page-dialog],[data-question-preview]').forEach(modal => modal.remove()); };
    }

    function applicationLanguage(root) {
        const button = document.getElementById('application-language');
        const selected = new URLSearchParams(location.search).get('lang');
        let arabic = selected === 'ar' || (selected !== 'en' && /^ar(?:-|$)/i.test(navigator.language));
        const listeners = [];
        const t = (en, ar) => arabic ? ar : en;
        function refresh() {
            document.documentElement.lang = t('en', 'ar');
            document.documentElement.dir = t('ltr', 'rtl');
            if (button) {
                button.hidden = false;
                button.lang = t('ar', 'en');
                button.textContent = t('العربية', 'English');
            }
            listeners.forEach(update => update());
        }
        if (button) button.onclick = () => {
            arabic = !arabic;
            refresh();
            const url = new URL(location.href);
            url.searchParams.set('lang', t('en', 'ar'));
            try { history.replaceState(history.state, '', url); } catch (_) { /* Embedded preview */ }
        };
        refresh();
        // Change copy in place: replacing the form would clear the file picker.
        function bind(selector, translation) {
            const node = root.querySelector(selector)?.firstChild;
            if (!node || node.nodeType !== Node.TEXT_NODE) return;
            const original = node.nodeValue;
            listeners.push(() => { node.nodeValue = t(original, translation); });
            node.nodeValue = t(original, translation);
        }
        bind('.application-loading', 'جارٍ تحميل تفاصيل الوظيفة…');
        return {t, bind, refresh, listeners};
    }

    function localizeApplication(root, language, page, settings, previewMode) {
        const {t, bind, listeners} = language;
        const fields = {
            name:'الاسم الكامل ', email:'البريد الإلكتروني ', phone:'رقم الهاتف', location:'مكان الإقامة الحالي',
            experience:'سنوات الخبرة', linkedin:'الملف الشخصي على LinkedIn', portfolio:'معرض الأعمال أو نماذج منها',
            cv:'تحميل السيرة الذاتية', 'resume-url':'رابط السيرة الذاتية'
        };
        for (const [key, label] of Object.entries(fields)) bind('label[for="candidate-' + key + '"]', label);
        bind('.application-form h2', 'التقدم لهذه الوظيفة');
        bind('.application-resume h3', 'السيرة الذاتية');
        bind('.application-file span', 'اختيار ملف');
        const file = root.querySelector('#candidate-cv');
        const showFilename = () => {
            root.querySelector('.application-file bdi').textContent = file.files?.[0]?.name || t('No file selected', 'لم يتم اختيار ملف');
        };
        file.addEventListener('change', showFilename);
        listeners.push(showFilename);
        bind('[data-resume-upload] .application-help', 'ملف PDF أو Word بحجم لا يتجاوز 10 ميغابايت.');
        bind('[data-resume-link] .application-help', 'استخدم رابط HTTPS يتيح لفريق التوظيف الاطلاع على سيرتك الذاتية.');
        bind('.application-consent span', 'أوافق على استخدام إيفورتس سوليوشنز لبياناتي وسيرتي الذاتية لأغراض التوظيف. قد تُراجع السير الذاتية المرفوعة بمساعدة أدوات الذكاء الاصطناعي، لكن قرارات التوظيف يتخذها أشخاص.');
        bind('.application-preview-note strong', 'معاينة فقط');
        bind('.application-preview-note a', 'العودة إلى صفحات الوظائف');
        bind('[data-preview-message]', 'هذه الصفحة لا تستقبل الطلبات.');
        bind('[data-resume-help]', settings.resume_policy === 'upload' ? 'يرجى تحميل ملف السيرة الذاتية للتقدم لهذه الوظيفة.'
            : settings.resume_policy === 'link' ? 'أضف رابط HTTPS عامًا لسيرتك الذاتية.' : 'حمّل سيرتك الذاتية أو أضف رابطًا لها. يمكنك تقديم الاثنين معًا.');
        root.querySelectorAll('[data-title],[data-description],[data-banner-headline],[data-company],input:not([type])')
            .forEach(node => { node.dir = 'auto'; });
        root.querySelectorAll('input[type=email],input[type=tel],input[type=url],input[type=number]')
            .forEach(input => { input.dir = 'ltr'; });

        const employment = new Map([['Full-time','دوام كامل'],['Part-time','دوام جزئي'],['Contract','تعاقد'],
            ['Temporary','مؤقت'],['Internship','تدريب'],['Freelance','عمل حر'],['Fixed-term','محدد المدة']]);
        const pay = settings.pay || {};
        const payBox = root.querySelector('[data-pay]');
        listeners.push(() => {
            const title = t(page.title, settings.arabic?.title || page.title);
            root.querySelector('[data-title]').textContent = title;
            root.querySelector('[data-description]').textContent = t(page.description, settings.arabic?.description || page.description);
            document.title = (previewMode ? t('Preview: ', 'معاينة: ') : '') + title + ' | Efforts Solutions';
            const arrangement = {onsite:t('On-site','حضوري'), hybrid:t('Hybrid','هجين'), remote:t('Remote','عن بُعد')};
            root.querySelector('[data-meta]').textContent = [page.location, t(page.employment_type,
                employment.get(page.employment_type) || page.employment_type), arrangement[settings.work_arrangement]].filter(Boolean).join(' · ');
            if (!pay.show) return;
            const amount = value => {
                try { return new Intl.NumberFormat('en', {style:'currency', currency:pay.currency,
                    currencyDisplay:'code', minimumFractionDigits:0, maximumFractionDigits:2}).format(Number(value)); }
                catch (_) { return String(value) + ' ' + String(pay.currency || ''); }
            };
            const range = pay.minimum && pay.maximum ? t('', 'من ') + amount(pay.minimum) + t(' – ', ' إلى ') + amount(pay.maximum)
                : pay.minimum ? t('From ', 'ابتداءً من ') + amount(pay.minimum) : pay.maximum ? t('Up to ', 'حتى ') + amount(pay.maximum) : '';
            const period = {hour:t('per hour','في الساعة'),day:t('per day','يوميًا'),month:t('per month','شهريًا'),year:t('per year','سنويًا')};
            payBox.textContent = [range ? range + ' ' + (period[pay.period] || period.month) : '', pay.note].filter(Boolean).join(' · ');
            payBox.hidden = !payBox.textContent;
        });
    }

    function arabicApplicationError(error) {
        if (error.status === 409) return 'تم تحديث إعلان الوظيفة. احتفظ بنسخة من إجاباتك ثم أعد تحميل الصفحة لمراجعة النموذج الجديد.';
        if ([404, 410].includes(error.status)) return 'لم تعد هذه الصفحة تستقبل الطلبات.';
        if (error.status === 429) return 'يرجى الانتظار قليلًا قبل إعادة المحاولة.';
        if (error.status === 413) return 'حجم الملف كبير جدًا. اختر ملفًا لا يتجاوز 10 ميغابايت.';
        if (error.status === 422) {
            if (/LinkedIn/i.test(error.message)) return 'أدخل رابطًا صحيحًا لصفحتك على LinkedIn أو اترك الحقل فارغًا.';
            if (/name and a valid email/i.test(error.message)) return 'أدخل اسمك وبريدًا إلكترونيًا صحيحًا.';
            if (/link/i.test(error.message)) return 'تحقق من الروابط واستخدم روابط HTTPS عامة.';
            return 'راجع البيانات وملف السيرة الذاتية ثم أعد المحاولة.';
        }
        return 'تعذر تأكيد إرسال طلبك. يرجى إعادة المحاولة.';
    }

    async function initPublicApplicationPage(root) {
        const language = applicationLanguage(root);
        const {t, bind} = language;
        const token = root.dataset.publicToken || '';
        const previewPageId = root.dataset.previewPageId || '';
        const previewMode = Boolean(previewPageId);
        try {
            const previewQuery = root.dataset.previewCompanyId
                ? '?company_id=' + encodeURIComponent(root.dataset.previewCompanyId) : '';
            const data = await request(previewMode
                ? '/api/job-application-pages/' + encodeURIComponent(previewPageId) + '/preview-data' + previewQuery
                : '/api/public/application-pages/' + encodeURIComponent(token),
                {credentials:previewMode ? 'same-origin' : 'omit', cache:'no-store'});
            const page = data.page;
            const settings = page.application_settings || {};
            const banner = settings.banner || {};
            const fields = settings.fields || {};
            const resumePolicy = settings.resume_policy || 'either';
            root.innerHTML = (previewMode ? '<aside class="application-preview-note" role="status"><span><strong>Preview only</strong> · <span data-preview-message>This page is not accepting applications.</span></span><a href="/#/jobApplications">Back to job pages</a></aside>' : '') +
                '<section class="application-banner" data-banner hidden><img data-banner-image alt="" referrerpolicy="no-referrer" hidden><div class="application-banner-content"><p data-banner-headline></p></div></section>' +
                '<section class="application-heading"><p class="application-eyebrow" data-company></p><h1 data-title></h1><p class="application-meta" data-meta></p><p class="application-pay" data-pay hidden></p></section>' +
                '<section class="application-description" data-description></section><section class="application-form"><h2>Apply for this role</h2><div data-alert class="application-alert" role="alert" hidden></div>' +
                '<form data-form enctype="multipart/form-data"><div class="application-grid"><div class="application-field"><label for="candidate-name">Full name <span aria-hidden="true">*</span></label><input id="candidate-name" name="candidate_name" autocomplete="name" maxlength="160" required></div>' +
                '<div class="application-field"><label for="candidate-email">Email address <span aria-hidden="true">*</span></label><input id="candidate-email" name="email" type="email" autocomplete="email" maxlength="254" required></div>' +
                '<div class="application-field" data-field="phone"><label for="candidate-phone">Phone</label><input id="candidate-phone" name="phone" type="tel" autocomplete="tel" maxlength="40"></div>' +
                '<div class="application-field" data-field="location"><label for="candidate-location">Current location</label><input id="candidate-location" name="location" autocomplete="address-level2" maxlength="180"></div>' +
                '<div class="application-field" data-field="experience"><label for="candidate-experience">Years of experience</label><input id="candidate-experience" name="years_experience" type="number" min="0" max="80" step="0.5" inputmode="decimal"></div>' +
                '<div class="application-field" data-field="linkedin"><label for="candidate-linkedin">LinkedIn profile</label><input id="candidate-linkedin" name="linkedin_url" type="url" placeholder="https://www.linkedin.com/in/…" maxlength="500" pattern="https://.+"></div>' +
                '<div class="application-field" data-field="portfolio"><label for="candidate-portfolio">Portfolio or work samples</label><input id="candidate-portfolio" name="portfolio_url" type="url" placeholder="https://…" maxlength="2048" pattern="https://.+"></div></div>' +
                '<div data-questions></div><section class="application-resume"><h3>Resume</h3><p class="application-help" data-resume-help></p><div class="application-field" data-resume-upload><label for="candidate-cv">Upload your CV or resume</label><div class="application-file"><span aria-hidden="true">Choose file</span><bdi aria-hidden="true"></bdi><input id="candidate-cv" name="file" type="file" accept=".pdf,.doc,.docx,application/pdf,application/msword,application/vnd.openxmlformats-officedocument.wordprocessingml.document"></div><p class="application-help">PDF or Word document, up to 10 MB.</p></div><div class="application-field" data-resume-link><label for="candidate-resume-url">Resume link</label><input id="candidate-resume-url" name="resume_url" type="url" pattern="https://.+" maxlength="2048" placeholder="https://…"><p class="application-help">Use a public HTTPS link and allow the hiring team to view it.</p></div></section>' +
                '<label class="application-consent"><input name="consent" type="checkbox" required><span>I agree that Efforts Solutions may use my details and the resume I provide for recruitment. Uploaded CVs may be reviewed with AI-assisted tools, but hiring decisions are made by people.</span></label>' +
                '<label class="application-honeypot" aria-hidden="true">Company website<input name="company_website" tabindex="-1" autocomplete="off"></label><button class="application-submit" type="submit">Submit application</button></form></section>';
            root.querySelector('[data-company]').textContent = page.company_name || 'Efforts Solutions';
            root.querySelector('[data-title]').textContent = page.title;
            root.querySelector('[data-description]').textContent = page.description;
            const bannerHost = root.querySelector('[data-banner]');
            const bannerHeadline = root.querySelector('[data-banner-headline]');
            const bannerImage = root.querySelector('[data-banner-image]');
            if (banner.headline || banner.image_url) {
                bannerHost.hidden = false;
                bannerHost.style.backgroundColor = /^#[0-9a-f]{6}$/i.test(banner.color || '') ? banner.color : '#173b47';
                if (banner.headline) bannerHeadline.textContent = banner.headline;
                else bannerHeadline.hidden = true;
                if (banner.image_url) { bannerImage.src = banner.image_url; bannerImage.hidden = false; }
            }
            for (const [key, enabled] of Object.entries({phone:fields.phone !== false,location:fields.location !== false,
                experience:fields.experience !== false,linkedin:fields.linkedin !== false,portfolio:fields.portfolio === true})) {
                const field = root.querySelector('[data-field="' + key + '"]');
                if (field) field.hidden = !enabled;
            }
            const uploadField = root.querySelector('[data-resume-upload]');
            const linkField = root.querySelector('[data-resume-link]');
            const uploadInput = root.querySelector('[name="file"]');
            const linkInput = root.querySelector('[name="resume_url"]');
            uploadField.hidden = resumePolicy === 'link';
            linkField.hidden = resumePolicy === 'upload';
            uploadInput.required = resumePolicy === 'upload';
            linkInput.required = resumePolicy === 'link';
            root.querySelector('[data-resume-help]').textContent = resumePolicy === 'upload'
                ? 'A CV or resume file is required for this role.' : resumePolicy === 'link'
                    ? 'Provide a public HTTPS link to your CV or resume.' : 'Upload a CV or provide a link. You may provide both.';
            const questions = Array.isArray(page.custom_questions) ? page.custom_questions : [];
            const questionHost = root.querySelector('[data-questions]');
            questions.forEach((question, index) => {
                const wrapper = document.createElement('div'); wrapper.className = 'application-field application-question';
                const label = document.createElement('label'); label.htmlFor = 'application-question-' + index; label.dir = 'auto';
                const preset = gulfQuestions.find(pair => pair[0] === question);
                language.listeners.push(() => {
                    const translated = settings.arabic?.questions;
                    const localized = translated && Object.hasOwn(translated, question) ? translated[question] : preset?.[1];
                    label.textContent = t(question, localized || question) + t(' (optional)', ' (اختياري)');
                });
                const input = document.createElement('input'); input.id = label.htmlFor; input.dataset.question = String(index); input.maxLength = 1000; input.autocomplete = 'off';
                wrapper.append(label, input); questionHost.append(wrapper);
            });
            const form = root.querySelector('[data-form]'), errorBox = root.querySelector('[data-alert]');
            localizeApplication(root, language, page, settings, previewMode);
            let lastError;
            const validateResume = () => {
                const file = uploadInput.files?.[0];
                let message = '';
                if (file && !/\.(pdf|doc|docx)$/i.test(file.name)) message = t('Choose a PDF or Word CV (.pdf, .doc or .docx).', 'اختر ملف سيرة ذاتية بصيغة PDF أو Word.');
                else if (file && file.size > 10 * 1024 * 1024) message = t('Choose a CV smaller than or equal to 10 MB.', 'اختر ملفًا لا يتجاوز 10 ميغابايت.');
                else if (resumePolicy === 'either' && !file && !linkInput.value.trim()) message = t('Upload a CV or provide a resume link.', 'حمّل سيرتك الذاتية أو أضف رابطًا لها.');
                uploadInput.setCustomValidity(message);
            };
            uploadInput.addEventListener('change', validateResume);
            linkInput.addEventListener('input', validateResume);
            if (previewMode) {
                form.querySelectorAll('input,textarea,select,button').forEach(control => { control.disabled = true; });
            }
            const submit = form.querySelector('[type=submit]');
            language.listeners.push(() => {
                if (uploadInput.validity.customError) validateResume();
                submit.textContent = previewMode ? t('Preview only','معاينة فقط')
                    : form.dataset.submitting ? t('Submitting…','جارٍ الإرسال…') : t('Submit application','إرسال الطلب');
                if (lastError) errorBox.textContent = t(lastError.message || 'Your application could not be sent. Please try again.', arabicApplicationError(lastError));
            });
            language.refresh();
            form.addEventListener('submit', async event => {
                event.preventDefault(); errorBox.hidden = true;
                if (previewMode || form.dataset.submitting === 'true') return;
                validateResume();
                if (!form.reportValidity()) return;
                form.dataset.submitting = 'true'; form.setAttribute('aria-busy','true');
                submit.disabled = true; submit.textContent = t('Submitting…','جارٍ الإرسال…');
                const formData = new FormData(form);
                const phone = formData.get('phone');
                if (phone) formData.set('phone', phone.replace(/[٠-٩۰-۹]/g, digit =>
                    String(digit.charCodeAt(0) - (digit >= '۰' ? 0x06f0 : 0x0660))));
                const candidateAnswers = {};
                form.querySelectorAll('[data-question]').forEach(input => {
                    if (input.value.trim()) candidateAnswers[input.dataset.question] = input.value.trim();
                });
                formData.set('answers', JSON.stringify(candidateAnswers));
                if (Number.isSafeInteger(page.version) && page.version > 0) formData.set('page_version', String(page.version));
                formData.set('application_language', t('en', 'ar'));
                try {
                    await request('/api/public/application-pages/' + encodeURIComponent(token) + '/applications',
                        {method:'POST', body:formData, credentials:'omit'});
                    const done = document.createElement('div'); done.className = 'application-alert is-success';
                    done.setAttribute('role','status'); done.setAttribute('aria-live','polite');
                    const heading = document.createElement('strong'); heading.textContent = 'Application received';
                    const message = document.createElement('p'); message.textContent = 'Thank you for applying. Your details and resume information have been shared with the hiring team.';
                    done.append(heading,message); done.tabIndex = -1; form.replaceWith(done);
                    bind('.is-success strong', 'تم استلام طلبك');
                    bind('.is-success p', 'شكرًا لتقديم طلبك. تمت مشاركة بياناتك ومعلومات سيرتك الذاتية مع فريق التوظيف.');
                    done.focus();
                } catch (failure) {
                    lastError = failure;
                    errorBox.className = 'application-alert is-error'; errorBox.hidden = false;
                    delete form.dataset.submitting; form.removeAttribute('aria-busy');
                    submit.disabled = false; language.refresh();
                    errorBox.tabIndex = -1; errorBox.focus();
                }
            });
        } catch (error) {
            const unavailable = [401, 403, 404, 410].includes(error.status);
            root.innerHTML = unavailable
                ? '<section class="application-unavailable"><h1>This application page is unavailable</h1><p>This job may have closed or the link may no longer be active.</p></section>'
                : '<section class="application-unavailable"><h1>Could not load the application</h1><p role="alert"></p><button type="button" class="application-submit">Try again</button></section>';
            bind('h1', unavailable ? 'صفحة التقديم غير متاحة' : 'تعذر تحميل صفحة التقديم');
            if (unavailable) bind('p', 'قد يكون التقديم قد انتهى أو أن الرابط لم يعد صالحًا.');
            if (!unavailable) {
                root.querySelector('[role="alert"]').textContent = error.message;
                bind('[role="alert"]', 'تعذر الاتصال بصفحة التقديم. يرجى إعادة المحاولة.');
                bind('button', 'إعادة المحاولة');
                root.querySelector('button').onclick = event => {
                    event.currentTarget.disabled = true;
                    initPublicApplicationPage(root);
                };
            }
        }
    }

    window.JobApplications = {mount};
    const publicRoot = document.getElementById('candidate-application');
    if (publicRoot) initPublicApplicationPage(publicRoot);
})();
