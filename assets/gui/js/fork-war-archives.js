// Fork: War Archives picker, loaded by module/webui/fork_war_archives.py inject().
// Adds an info line under the help text of the WarArchives event dropdown and a
// button under the dropdown that opens a centered, searchable popup.
// window.forkWarArchives = {archive id: [Japanese, Korean, English]} is set right before this file.
(function () {
    if (window.__forkWaInit) {
        return;
    }
    window.__forkWaInit = true;

    var NAME = 'WarArchives_Campaign_Event';
    var SCOPE = 'pywebio-scope-arg_container-select-' + NAME;
    var overlay = null;
    var box = null;
    var list = null;
    var search = null;
    var count = null;
    var opener = null;
    var cursor = -1;

    // pywebio keeps option values JSON-encoded ("\"war_archives_...\""), the raw value is what select.value takes
    function archiveId(value) {
        try {
            var parsed = JSON.parse(value);
            return typeof parsed === 'string' ? parsed : value;
        } catch (e) {
            return value;
        }
    }

    function data(value) {
        var all = window.forkWarArchives || {};
        return all[archiveId(value)] || null;
    }

    function month(id) {
        var m = /(\d{4})(\d{2})\d{2}/.exec(id);
        return m ? m[1] + '-' + m[2] : '';
    }

    function esc(s) {
        return String(s).replace(/[&<>"']/g, function (c) {
            return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
        });
    }

    function koHtml(d) {
        return d && d[1]
            ? '<span>' + esc(d[1]) + '</span>'
            : '<span class="fork-wa-miss">한국명 미수집</span>';
    }

    function findSelect() {
        return document.querySelector('select[name="' + NAME + '"]');
    }

    function infoHtml(value) {
        var d = data(value);
        if (!d) {
            return esc(archiveId(value));
        }
        return esc(d[0] || '-') + ' / ' + koHtml(d) + ' / ' + esc(d[2])
            + ' <span class="fork-wa-date">' + month(archiveId(value)) + '</span>';
    }

    function syncInfo(select) {
        var scope = document.getElementById(SCOPE);
        var info = scope && scope.querySelector('.fork-wa-info');
        if (!info) {
            return;
        }
        var value = select.value;
        if (info.getAttribute('data-value') !== value) {
            info.setAttribute('data-value', value);
            info.innerHTML = infoHtml(value);
        }
    }

    function decorate(select) {
        if (select.getAttribute('data-fork-wa')) {
            syncInfo(select);
            return;
        }
        var scope = document.getElementById(SCOPE);
        var group = select.closest('.form-group');
        if (!scope || !group) {
            return;
        }
        select.setAttribute('data-fork-wa', '1');

        // Info line: one more line of the left column, styled like the help text
        // ("--arg-help--" in the style attribute is what alas.css and the themes match).
        var info = document.createElement('p');
        info.className = 'fork-wa-info';
        info.setAttribute('style', 'white-space: normal;--arg-help--');
        var left = scope.firstElementChild;
        if (left && left !== group && left.tagName === 'DIV') {
            left.appendChild(info);
        } else {
            group.appendChild(info);
        }

        // Button: under the dropdown, inside the right column, stock button colours
        if (!select.disabled) {
            var btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'btn btn-off fork-wa-btn';
            btn.textContent = '목록에서 고르기';
            btn.addEventListener('click', function () {
                openPopup(btn);
            });
            var wrap = select.closest('.bootstrap-select') || select;
            wrap.insertAdjacentElement('afterend', btn);
        }

        select.addEventListener('change', function () {
            syncInfo(select);
        });
        syncInfo(select);
    }

    function ensurePopup() {
        if (overlay) {
            return;
        }
        overlay = document.createElement('div');
        overlay.className = 'fork-wa-overlay';
        overlay.innerHTML = '<div class="modal-content fork-wa-box" role="dialog" aria-modal="true" aria-label="작전문서 목록">'
            + '<div class="modal-header fork-wa-head"><h5 class="modal-title">작전문서 목록<span class="fork-wa-count"></span></h5>'
            + '<button type="button" class="close fork-wa-close" aria-label="닫기">&times;</button></div>'
            + '<div class="modal-body fork-wa-body">'
            + '<input class="form-control fork-wa-search" type="search" placeholder="일본어, 한국어, 영어 이름으로 검색">'
            + '<div class="fork-wa-list" role="listbox"></div></div></div>';
        document.body.appendChild(overlay);
        box = overlay.querySelector('.fork-wa-box');
        list = overlay.querySelector('.fork-wa-list');
        search = overlay.querySelector('.fork-wa-search');
        count = overlay.querySelector('.fork-wa-count');
        overlay.querySelector('.fork-wa-close').addEventListener('click', closePopup);
        overlay.addEventListener('mousedown', function (e) {
            if (e.target === overlay) {
                closePopup();
            }
        });
        search.addEventListener('input', function () {
            render();
            move(list.querySelector('.fork-wa-item') ? 0 : -1);
        });
        list.addEventListener('click', function (e) {
            var item = e.target.closest('.fork-wa-item');
            if (item) {
                pick(item.getAttribute('data-id'));
            }
        });
        overlay.addEventListener('keydown', onKey);
    }

    function items() {
        return list.querySelectorAll('.fork-wa-item');
    }

    function move(index) {
        var all = items();
        if (cursor >= 0 && all[cursor]) {
            all[cursor].classList.remove('fork-wa-cur');
        }
        cursor = all.length ? Math.max(0, Math.min(index, all.length - 1)) : -1;
        if (cursor >= 0) {
            all[cursor].classList.add('fork-wa-cur');
            all[cursor].scrollIntoView({block: 'nearest'});
        }
    }

    function onKey(e) {
        if (e.key === 'Escape') {
            e.preventDefault();
            closePopup();
        } else if (e.key === 'ArrowDown') {
            e.preventDefault();
            move(cursor + 1);
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            move(cursor - 1);
        } else if (e.key === 'Enter') {
            var all = items();
            var target = all.length === 1 ? all[0] : all[cursor];
            if (target) {
                e.preventDefault();
                pick(target.getAttribute('data-id'));
            }
        } else if (e.key === 'Tab') {
            // Keep focus inside the popup
            e.preventDefault();
            (document.activeElement === search ? overlay.querySelector('.fork-wa-close') : search).focus();
        }
    }

    function render() {
        var select = findSelect();
        if (!select) {
            closePopup();
            return;
        }
        var term = search.value.trim().toLowerCase();
        var rows = [];
        // Options of the dropdown itself, so the server's own list and order apply
        Array.prototype.forEach.call(select.options, function (o) {
            // The dropdown's leading blank option is not an archive
            if (!archiveId(o.value)) {
                return;
            }
            var d = data(o.value) || ['', '', o.textContent];
            if (term && !d.some(function (s) {
                return s && s.toLowerCase().indexOf(term) >= 0;
            })) {
                return;
            }
            rows.push('<button type="button" role="option" tabindex="-1" class="fork-wa-item'
                + (o.value === select.value ? ' fork-wa-sel' : '') + '" data-id="' + esc(o.value) + '">'
                + '<span class="fork-wa-name">' + esc(d[0] || d[2]) + '</span>'
                + '<span class="fork-wa-sub">' + koHtml(d) + '<span>' + esc(d[2]) + '</span>'
                + '<span class="fork-wa-date">' + month(archiveId(o.value)) + '</span></span></button>');
        });
        list.innerHTML = rows.length ? rows.join('') : '<div class="fork-wa-empty">검색 결과 없음</div>';
        count.textContent = ' ' + rows.length + '개';
        cursor = -1;
    }

    function place() {
        // Below the Alas header (window title bar and its buttons stay usable),
        // box centered over the settings column so the right-side outline is not covered
        var header = document.getElementById('pywebio-scope-header');
        var top = header ? Math.max(0, Math.round(header.getBoundingClientRect().bottom)) : 0;
        overlay.style.top = top + 'px';
        var column = document.getElementById('pywebio-scope-groups');
        var rect = column ? column.getBoundingClientRect() : null;
        var width = box.offsetWidth;
        var left = rect && rect.width > 0
            ? rect.left + (rect.width - width) / 2
            : (window.innerWidth - width) / 2;
        box.style.left = Math.round(Math.max(8, Math.min(left, window.innerWidth - width - 8))) + 'px';
    }

    function openPopup(btn) {
        var select = findSelect();
        if (!select) {
            return;
        }
        ensurePopup();
        opener = btn || null;
        syncInfo(select);
        search.value = '';
        render();
        overlay.classList.add('fork-wa-open');
        place();
        var all = items();
        for (var i = 0; i < all.length; i++) {
            if (all[i].classList.contains('fork-wa-sel')) {
                move(i);
                all[i].scrollIntoView({block: 'center'});
                break;
            }
        }
        search.focus();
    }

    function isOpen() {
        return overlay && overlay.classList.contains('fork-wa-open');
    }

    function closePopup() {
        if (!isOpen()) {
            return;
        }
        overlay.classList.remove('fork-wa-open');
        if (opener && document.body.contains(opener)) {
            opener.focus();
        }
        opener = null;
    }

    function pick(id) {
        // Look it up again: switching task or redrawing the group replaces the select
        var select = findSelect();
        if (!select) {
            closePopup();
            return;
        }
        select.value = id;
        select.dispatchEvent(new Event('input', {bubbles: true}));
        select.dispatchEvent(new Event('change', {bubbles: true}));
        closePopup();
    }

    function scan() {
        var select = findSelect();
        if (select) {
            decorate(select);
        } else {
            closePopup();
        }
    }

    window.addEventListener('resize', function () {
        if (isOpen()) {
            place();
        }
    });
    new MutationObserver(scan).observe(document.body, {childList: true, subtree: true});
    scan();
})();
