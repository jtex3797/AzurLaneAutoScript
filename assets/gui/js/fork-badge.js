// Fork badge: a puzzle-piece mark on the GUI parts this fork added to upstream
// Alas, so they can be told apart from upstream's own settings and found for
// editing. Hovering the mark shows the feature and the file that implements it.
// The left aside is not marked (user's choice, 2026-12-05).
//
// Loaded once per GUI session by inject_fork_badge() in
// module/webui/fork_widgets.py; style in assets/gui/css/alas-fork.css
// (.fork-badge). pywebio redraws scopes all the time, so a MutationObserver
// rescans and every marked element carries data-fork-badged.
(function () {
    if (window.forkBadge) {
        window.forkBadge.scan();
        return;
    }

    // Fork toasts start with this invisible character (FORK_MARK in fork_widgets.py)
    var MARK = '⁠';
    var PIECE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5H9.8V3.6a2.2 2.2 0 1 1 4.4 0V5H19V9.8h1.4a2.2 2.2 0 1 1 0 4.4H19V19H5V14.2h1.4a2.2 2.2 0 1 0 0-4.4H5Z"/></svg>';

    // Settings rows: the title element of the option's container. The scope id
    // is arg_container-<type>-<Task>_<Group>_<Arg>, and a group shared by
    // several tasks (EventGeneral) appears under each of them.
    var TITLES = [
        {
            selector: '[id^="pywebio-scope-arg_container-"][id$="_EventGeneral_CoalitionEntrance"] [style*="--arg-title--"]',
            name: '연합 작전 화면으로 가는 길',
            file: 'module/fork_coalition_entrance.py'
        },
        {
            selector: '#pywebio-scope-arg_container-select-WarArchives_Campaign_Event [style*="--arg-title--"]',
            name: '작전문서 이벤트 고르기',
            file: 'module/webui/fork_war_archives.py, assets/gui/js/fork-war-archives.js'
        }
    ];

    // Fork toasts, told apart by a word of their text
    var TOASTS = [
        {word: '동기화', name: '원본 저장소 동기화 감시', file: 'module/webui/workflow_checker.py'},
        {word: '점검', name: '일본 서버 점검 안내', file: 'module/webui/maintenance_checker.py'}
    ];

    // Buttons by their exact label
    var BUTTONS = [
        {label: '한국어', name: '한국어 화면', file: 'module/config/i18n/ko-KR.json'}
    ];

    function badge(name, file, corner) {
        var span = document.createElement('span');
        span.className = corner ? 'fork-badge fork-badge-corner' : 'fork-badge';
        span.setAttribute('data-fork-tip', '우리 기능: ' + name + '\n' + file);
        span.innerHTML = PIECE;
        return span;
    }

    function done(el) {
        if (el.getAttribute('data-fork-badged')) {
            return true;
        }
        el.setAttribute('data-fork-badged', '1');
        return false;
    }

    function scan() {
        TITLES.forEach(function (rule) {
            document.querySelectorAll(rule.selector).forEach(function (el) {
                if (!done(el)) {
                    el.insertBefore(badge(rule.name, rule.file, false), el.firstChild);
                }
            });
        });
        document.querySelectorAll('.toastify').forEach(function (el) {
            var text = el.textContent || '';
            if (text.charAt(0) !== MARK || done(el)) {
                return;
            }
            var rule = TOASTS.filter(function (r) { return text.indexOf(r.word) >= 0; })[0];
            var name = rule ? rule.name : '알림';
            var file = rule ? rule.file : 'module/webui/fork_widgets.py';
            el.insertBefore(badge(name, file, false), el.firstChild);
        });
        document.querySelectorAll('button').forEach(function (el) {
            var label = (el.textContent || '').trim();
            var rule = BUTTONS.filter(function (r) { return r.label === label; })[0];
            if (!rule || done(el)) {
                return;
            }
            el.classList.add('fork-badge-host');
            el.appendChild(badge(rule.name, rule.file, true));
        });
    }

    var pending = false;
    new MutationObserver(function () {
        if (pending) {
            return;
        }
        pending = true;
        requestAnimationFrame(function () {
            pending = false;
            scan();
        });
    }).observe(document.body, {childList: true, subtree: true});

    window.forkBadge = {scan: scan};
    scan();
})();
