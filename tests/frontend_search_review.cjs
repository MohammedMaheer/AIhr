// Exercise the search page from form submission through rendering with synthetic responses only.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');
const script = name => fs.readFileSync('static/js/' + name + '.js', 'utf8');
const main = script('main');
const flush = () => new Promise(resolve => setImmediate(resolve));
const response = (data, status = 200) => ({ok: status === 200, status, json: async () => data});

function section(start, end) {
    const from = main.indexOf(start);
    const to = main.indexOf(end, from);
    assert(from >= 0 && to > from, 'Missing search source section: ' + start);
    return main.slice(from, to);
}

async function run() {
    const dom = new JSDOM('', {url:'https://qa.invalid', runScripts:'outside-only'});
    const w = dom.window, d = w.document;
    const find = selector => d.querySelector(selector);
    const calls = [], replies = [], saved = [];
    const folder = {bucket:'fixture', path:'Selected'};
    w.currentUser = {id:7, user_type:'tenant_user', company:{company_id:3}};
    w.Request = global.Request;
    w.console.log = w.console.debug = w.console.warn = w.console.error = () => {};
    w.fetch = async (path, options) => {
        if (path === '/api/resume-folders') {
            return response({success:true, supported:true, folders:[folder], tags:['Design']});
        }
        calls.push({path, body:options?.body});
        assert(replies.length, 'Unexpected request: ' + path);
        return replies.shift();
    };
    const timeout = w.setTimeout.bind(w);
    w.setTimeout = (fn, ms) => ms === 300 ? queueMicrotask(fn) : timeout(fn, ms);
    w.loadCandidateData = () => {};
    w.saveSearchToHistory = query => saved.push(query);
    for (const name of ['security', 'resume-folders', 'similar-candidates']) w.eval(script(name));
    const template = section('searchResumes: `', 'history: `');
    d.body.innerHTML = w.eval('const maxResults = 7; ({' + template + '}).searchResumes');
    w.eval(section('function destroyCanvasCharts(', 'async function checkAuthAndLoadUser(') +
        'let activePageCleanup;' + section('function initializeSearchPage()', 'function initializeVectorSearchPage()') +
        ';initializeSearchPage(); window.disposeSearch = activePageCleanup;');
    await flush();

    function refine(query) {
        find('#bottom-chat-input').value = query;
        find('#bottom-send-button').click();
    }
    function settled() {
        assert.equal(find('#candidate-count').hasAttribute('aria-busy'), false);
        assert.equal(find('.ai-search-state'), null, 'Neither panel should keep a loading indicator');
        assert.equal(replies.length, 0);
    }
    const row = (id, name, score) => ({id, gemini_analysis:{success:true, match_score:score,
        hr_scorecard:{candidate_overview:{name, overall_match_score:score}}}});
    try {
        find('[data-folder="0"]').click();
        find('[data-tag="Design"]').click();
        let finish;
        replies.push(response({task_id:'first', status:'pending'}), response({status:'completed'}),
            new Promise(resolve => { finish = resolve; }));
        find('#chat-input').value = 'Design lead';
        find('#chat-input').dispatchEvent(new w.KeyboardEvent('keypress', {key:'Enter'}));
        await flush();
        assert.deepEqual(calls.map(call => call.path), ['/api/hr-scorecard-search',
            '/api/hr-scorecard-task-status/first', '/api/hr-scorecard-task-results/first']);
        assert.equal(find('#candidate-count').getAttribute('aria-busy'), 'true');
        assert(!find('#results-area').classList.contains('opacity-0'));
        assert(!find('#bottom-chat-container').classList.contains('pointer-events-none'));
        assert.equal(d.querySelectorAll('.ai-search-state').length, 2, 'Completed status still needs results');
        finish(response({assessment_incomplete:true, results:[row(1, 'First', 91), row(2, 'Second', 74)]}));
        await flush();
        settled();
        assert.match(find('#candidate-count').textContent, /2 results.*Partial/);
        assert(find('#export-all-btn'));
        assert.equal(find('.professional-candidate-info h1').textContent, 'First');
        const second = d.querySelectorAll('.candidate-list-item')[1];
        second.dispatchEvent(new w.KeyboardEvent('keydown', {key:' '}));
        assert.equal(find('.candidate-list-item.active'), second);
        assert.equal(find('.professional-resume-card').dataset.searchResultId, '2');
        assert.equal(find('.professional-score-text').textContent, '74%');

        replies.push(response({detail:'Company has reached maximum search limit.'}, 400));
        refine('Name lookup');
        await flush();
        settled();
        assert.match(find('#results-container').textContent, /Search Limit Reached/);
        assert.equal(find('#bottom-chat-input').value, 'Name lookup');
        assert.equal(find('#criteria-hint'), null);
        assert.equal(find('.candidate-list-item, .professional-resume-card, #export-all-btn'), null);
        assert.equal(find('#candidate-count').textContent, '0 results');
        assert.deepEqual(saved, ['Design lead']);

        replies.push(response({task_id:'retry', status:'pending'}), response({status:'completed'}),
            response({results:[{id:3, gemini_analysis:{success:false, scorecard_type:'candidate_name_match',
                hr_scorecard:{candidate_overview:{name:'Synthetic Name', match_status:'Name match'}}}}]}));
        refine('Name lookup');
        await flush();
        settled();
        assert.equal(find('#candidate-count').textContent, '1 result');
        assert.equal(find('.candidate-list-score-status').textContent, 'Name match');
        assert.equal(find('.professional-match-status').textContent, 'Name match');
        assert.equal(find('.candidate-list-score-value, .professional-score-circle, #export-all-btn, .js-export-candidate-report, #criteria-hint'), null);
        assert(!find('#results-container').textContent.includes('AI Analysis'));

        replies.push(response({task_id:'failed', status:'pending'}),
            response({status:'failed', error_message:'Synthetic internal detail'}));
        refine('Failed assessment');
        await flush();
        settled();
        assert.match(find('#results-container').textContent, /went wrong/i);
        assert(!d.body.textContent.includes('Synthetic internal detail'));
        assert.equal(find('[data-find-similar]'), null);
        assert.deepEqual(saved, ['Design lead', 'Name lookup']);

        replies.push(response({task_id:'empty', status:'pending'}), response({status:'completed'}),
            response({results:[], total_results:0}));
        refine('Specific design role');
        find('[data-reset]').click();
        await flush();
        settled();
        assert.match(find('#results-container').textContent, /No Candidates Found/);
        assert.equal(w.ResumeFolders.getSelection(), null);
        assert.equal(find('#result-search-scope').textContent, 'All folders');
        assert(!calls.some(call => call.path === '/api/similar-candidates'));
        replies.push(response({success:true, results:[]}));
        find('[data-find-similar]').click();
        await flush();
        const preview = calls.at(-1);
        assert.equal(preview.path, '/api/similar-candidates');
        assert.equal(calls.filter(call => call.path === '/api/hr-scorecard-search').length, 5);
        assert.equal(preview.body.get('query'), 'Specific design role');
        assert.equal(preview.body.get('result_count'), '7');
        assert.deepEqual(JSON.parse(preview.body.get('folders')), [folder]);
        assert.deepEqual(JSON.parse(preview.body.get('filters')), {tags:['Design']});
        find('[data-similar-dialog] [data-close]').click();
        await flush();
        settled();

        // A delayed report must not replace a live search on the same mounted page.
        w.eval(section('window.loadSavedSearch = async', 'function saveSearchToHistory('));
        w.loadPage = () => {};
        replies.push(new Promise(resolve => { finish = resolve; }));
        const pending = w.loadSavedSearch(12, 'Old report');
        await new Promise(resolve => timeout(resolve, 40));
        assert.equal(calls.at(-1).path, '/api/search-results/12');
        replies.push(response({task_id:'latest', status:'pending'}), response({status:'completed'}),
            response({results:[row(4, 'Latest', 90)]}));
        refine('Latest role');
        await flush();
        finish(response({success:true, results:[row(5, 'Stale', 93)]}));
        await pending;
        settled();
        assert.equal(find('.professional-candidate-info h1').textContent, 'Latest');
    } finally {
        w.disposeSearch();
        w.close();
    }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
