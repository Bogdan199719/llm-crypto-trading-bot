async function fetchStatus() {
    try {
        const resp = await fetch('/web/control/status', { credentials: 'same-origin' });
        if (!resp.ok) {
            return;
        }
        const data = await resp.json();
        const hbEl = document.getElementById('heartbeat-status');
        if (hbEl) {
            const age = data.heartbeat_age_seconds;
            const ok = age < 300;
            hbEl.textContent = `${ok ? 'Активен' : 'Нет сигнала'} · ${age} сек`;
            hbEl.className = ok ? 'text-success' : 'text-danger';
        }
    } catch (e) {
        console.debug('Status refresh failed:', e);
    }
}

async function controlAction(action) {
    const confirmationText = {
        'pause': 'Поставить торговлю на паузу?',
        'resume': 'Возобновить торговлю?',
        'safe-mode': 'Включить защитный режим? Новые сделки будут заблокированы.',
        'safe-mode-disable': 'Выключить защитный режим?',
    }[action] || 'Выполнить действие?';

    if (!window.confirm(confirmationText)) {
        return;
    }

    const resp = await fetch(`/web/control/${action}`, {
        method: 'POST',
        credentials: 'same-origin',
    });
    const data = await resp.json();
    if (!resp.ok) {
        alert(data.detail || 'Действие не выполнено.');
        return;
    }
    alert(data.message || 'Готово.');
    window.location.reload();
}

async function changeMode(mode) {
    const messages = {
        DRY_RUN: 'Переключить бота в режим Демо?',
        PAPER: 'Переключить бота в режим Тестнет?',
        LIVE: 'Включить боевой режим LIVE? Будут выставляться реальные ордера.',
    };

    if (!window.confirm(messages[mode] || 'Сменить режим?')) {
        return;
    }

    const resp = await fetch('/web/control/mode', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode }),
    });
    const data = await resp.json();
    if (!resp.ok) {
        alert(data.detail || 'Не удалось сменить режим.');
        return;
    }
    alert(`Режим изменён на ${data.mode}.`);
    window.location.reload();
}

fetchStatus();
setInterval(fetchStatus, 30000);
