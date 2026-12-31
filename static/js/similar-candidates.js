(function () {
    'use strict';
    const identity = () => JSON.stringify([window.currentUser?.id, window.currentUser?.user_type, window.currentUser?.company]);
    const esc = value => {
        const node = document.createElement('span');
        node.textContent = String(value ?? '');
        return node.innerHTML.replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    };
    async function request(scope, signal, nearOnly = false) {
        const form = new FormData();
        form.set('query', scope.query);
        form.set('result_count', String(scope.count));
        if (scope.folders.length) form.set('folders', JSON.stringify(scope.folders));
        form.set('filters', JSON.stringify(scope.filters));
        if (nearOnly) form.set('near_only', 'true');
        const response = await fetch('/api/similar-candidates', {method:'POST', body:form,
            credentials:'same-origin', signal});
        const value = await response.json();
        if (!response.ok || value.success !== true || !Array.isArray(value.results)) throw new Error('Unavailable');
        return value;
    }

    function requirement(item) {
        const labels = {skill:'Skill', location:'Location', experience_years:'Experience', language:'Language'};
        let required = String(item.required ?? '').slice(0, 200);
        const years = item.criterion === 'experience_years' && required.match(/^(>=|<=|<|>)\s*(\d+(?:\.\d+)?)$/);
        if (years) {
            const prefix = {'>=':'At least', '<=':'At most', '<':'Under', '>':'More than'}[years[1]];
            required = prefix + ' ' + years[2] + (Number(years[2]) === 1 ? ' year' : ' years');
        }
        return (labels[item.criterion] || 'Requirement') + ': ' + required;
    }

    function render(output, rows) {
        output.innerHTML = '<p class="workspace-count">'+rows.length+' similar profile'+(rows.length === 1 ? '' : 's')+'</p><ol class="similar-candidates-list">' +
            rows.map(row => {
                const years = Number.isFinite(row.experience_years) ? row.experience_years+' years' : 'Experience not recorded';
                const misses = Array.isArray(row.unmet_criteria) ? row.unmet_criteria : [];
                const download = typeof row.file_path === 'string' && row.file_path.startsWith('gs://')
                    ? '<a class="workspace-icon-button" href="/api/download-resume?file_path='+encodeURIComponent(row.file_path)+'" aria-label="Download '+esc(row.file_name)+'" title="Download CV"><i class="fas fa-download" aria-hidden="true"></i></a>' : '';
                const matched = Array.isArray(row.matched_criteria) ? row.matched_criteria : [];
                const reasons = matched.map(requirement);
                return '<li><div class="similar-candidates-row"><strong>'+esc(row.file_name || 'CV')+'</strong>'+download+'</div>' +
                    '<p class="workspace-muted">'+esc(years)+' &middot; '+esc(row.location || 'Location not recorded')+'</p>' +
                    (reasons.length ? '<p class="similar-candidates-shared">Matches: '+esc(reasons.join(' · '))+'</p>' : '') +
                    '<p class="similar-candidates-gap">'+(misses.length ? 'Not matched or not confirmed:' : 'Requirements need CV review.')+'</p>' +
                    (misses.length ? '<ul>'+misses.map(m=>'<li>'+esc(requirement(m))+'</li>').join('')+'</ul>' : '')+'</li>';
            }).join('')+'</ol>';
    }

    function offer(root, data) {
        if (!root || root.querySelector('[data-find-similar]') || !Array.isArray(data.results) || data.results.length ||
            typeof data.query !== 'string' || !data.query.trim() || !Array.isArray(data.folder_filters) ||
            !data.resume_filters || typeof data.resume_filters !== 'object' || Array.isArray(data.resume_filters) ||
            data.similar_scope_identity !== identity()) return;
        const scope = JSON.parse(JSON.stringify({query:data.query, folders:data.folder_filters,
            filters:data.resume_filters, count:data.requested_result_count || 10}));
        const owner = identity();
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.findSimilar = '';
        button.className = 'workspace-button is-primary similar-candidates-action';
        button.innerHTML = '<i class="fas fa-search" aria-hidden="true"></i>Search for similar candidates';
        root.firstElementChild?.append(button);
        button.addEventListener('click', () => {
            if (document.querySelector('[data-similar-dialog]') || owner !== identity()) return;
            const modal = document.createElement('div');
            modal.dataset.similarDialog = '';
            modal.className = 'workspace-overlay';
            modal.innerHTML = '<section class="workspace-dialog similar-candidates-dialog"><header><h3>Closest available profiles</h3>' +
                '<button type="button" data-close class="workspace-icon-button" aria-label="Close similar candidates" title="Close"><i class="fas fa-times" aria-hidden="true"></i></button></header>' +
                '<div class="workspace-dialog-body"><p class="similar-candidates-note">Similar profiles, not verified exact matches. Original folders, tags and dates are retained.</p>' +
                '<p class="workspace-muted similar-candidates-query"></p><div data-suggestions role="status" aria-live="polite"></div></div>' +
                '<footer><span class="workspace-muted">Indexed details may be incomplete. Check the original CV.</span><button type="button" data-close class="workspace-button">Close</button></footer></section>';
            modal.querySelector('.similar-candidates-query').textContent = scope.query;
            document.body.append(modal);
            window.bindScheduleDialog?.(modal, 'Similar candidates', button);
            let controller, timer;
            const alive = () => modal.isConnected && button.isConnected && root.isConnected && owner === identity();
            const close = () => {controller?.abort(); clearTimeout(timer); modal.remove();};
            modal.querySelectorAll('[data-close]').forEach(node => node.addEventListener('click', close));
            modal.addEventListener('click', event => {if (event.target === modal) close();});
            const cleanup = new MutationObserver(() => {
                if (!alive()) {cleanup.disconnect(); close();}
            });
            cleanup.observe(document.body, {childList:true, subtree:true});
            const output = modal.querySelector('[data-suggestions]');
            async function load() {
                if (!alive() || button.disabled) return;
                button.disabled = true;
                output.textContent = 'Finding the closest profiles...';
                controller = new AbortController();
                timer = setTimeout(() => controller.abort(), 20000);
                try {
                    const value = await request(scope, controller.signal);
                    if (!alive()) return;
                    if (!value.results.length) {
                        output.textContent = 'No profiles are available within the selected folders, tags and dates.';
                        return;
                    }
                    render(output, value.results);
                } catch (_) {
                    if (!alive()) return;
                    output.innerHTML = '<p role="alert">Similar candidates could not be loaded. Please try again.</p><button type="button" data-retry class="workspace-button"><i class="fas fa-redo" aria-hidden="true"></i>Try again</button>';
                    output.querySelector('[data-retry]').addEventListener('click', load);
                } finally {clearTimeout(timer); button.disabled = false;}
            }
            load();
        });
    }
    let dispose;
    function reset() {
        dispose?.();
        dispose = undefined;
    }

    function supplement(root, data) {
        reset();
        const exact = root?.querySelector('.split-view-container');
        if (!exact || data.has_strict_criteria !== true || !data.results?.length ||
            !data.query?.trim() || data.similar_scope_identity !== identity() ||
            !Array.isArray(data.folder_filters) || !data.resume_filters ||
            typeof data.resume_filters !== 'object' || Array.isArray(data.resume_filters) ||
            data.results.some(r => !r.file_path || r.gemini_analysis?.scorecard_type === 'candidate_name_match')) return;

        // Scorecard paths are bucket-relative. Local previews use gs:// URIs.
        const key = path => String(path).replace(/^gs:\/\/[^/]+\//, '').replace(/^\/+/, '');
        const originals = new Set(data.results.map(r => key(r.file_path)));
        const scope = JSON.parse(JSON.stringify({query:data.query, folders:data.folder_filters,
            filters:data.resume_filters, count:Math.min(10, data.requested_result_count || 10)}));
        const owner = identity();
        const bar = document.createElement('div');
        bar.className = 'match-switch';
        bar.setAttribute('role', 'group');
        bar.setAttribute('aria-label', 'Candidate matches');
        bar.innerHTML = '<button type="button" aria-pressed="true" aria-controls="candidate-list">Exact matches <span>'+data.results.length+'</span></button>' +
            '<button type="button" aria-pressed="false" aria-controls="similar-panel">Similar <span aria-live="polite">...</span></button>';
        const [first, second] = bar.querySelectorAll('button');
        const panel = document.createElement('section');
        panel.id = 'similar-panel';
        panel.hidden = true;
        panel.setAttribute('aria-label', 'Similar candidates');
        panel.innerHTML = '<div class="similar-content"><h3>Similar candidates</h3>' +
            '<p class="similar-warning"><i class="fas fa-circle-info" aria-hidden="true"></i> Not exact matches. At least one requirement is missing or unconfirmed.</p>' +
            '<p class="workspace-muted">Same folders, tags and dates. Based on indexed CV details, not a full scorecard.</p>' +
            '<div data-suggestions role="status" aria-live="polite"></div></div>';
        const output = panel.querySelector('[data-suggestions]');
        root.classList.add('has-similar');
        root.prepend(bar);
        root.append(panel);
        function select(similar) {
            exact.hidden = similar;
            panel.hidden = !similar;
            first.setAttribute('aria-pressed', String(!similar));
            second.setAttribute('aria-pressed', String(similar));
        }
        first.onclick = () => select(false);
        second.onclick = () => select(true);
        panel.addEventListener('keydown', event => {
            if (event.key === 'Escape') { select(false); first.focus(); }
        });
        let controller, timer;
        const alive = () => root.isConnected && bar.isConnected && identity() === owner;
        const observer = new MutationObserver(() => { if (!alive()) reset(); });
        observer.observe(document.body, {childList:true, subtree:true});
        dispose = () => {
            observer.disconnect();
            controller?.abort();
            clearTimeout(timer);
            exact.hidden = false;
            bar.remove();
            panel.remove();
            root.classList.remove('has-similar');
        };

        async function load() {
            if (!alive()) return;
            controller = new AbortController();
            timer = setTimeout(() => controller.abort(), 15000);
            output.textContent = 'Finding similar profiles...';
            const count = second.querySelector('span');
            count.textContent = '...';
            try {
                const {results} = await request(scope, controller.signal, true);
                if (!alive()) return;
                const seen = new Set(originals);
                const rows = results.filter(row => {
                    if (!row.file_path || !row.unmet_criteria?.length || seen.has(key(row.file_path))) return false;
                    seen.add(key(row.file_path));
                    return true;
                });
                count.textContent = String(rows.length);
                if (rows.length) render(output, rows);
                else output.textContent = 'No additional close matches in this selection.';
            } catch (_) {
                if (!alive()) return;
                count.textContent = '';
                output.innerHTML = '<p>Similar matches are temporarily unavailable.</p><button type="button" class="workspace-button">Try again</button>';
                output.querySelector('button').onclick = load;
            } finally { clearTimeout(timer); }
        }
        load();
    }

    window.SimilarCandidates = {offer, supplement, reset, requirement};
})();
