/*
 * Shared time formatting for LogShift pages.
 *
 * Log tools show precise, sortable times: 24-hour, with milliseconds, in
 * one stated timezone. Heartbeats and "last seen" read better as relative
 * times, with the exact time kept in a tooltip.
 */
(function () {
    "use strict";

    const pad = (n, width = 2) => String(n).padStart(width, "0");

    function toDate(value) {
        if (!value) return null;
        const date = value instanceof Date ? value : new Date(value);
        return Number.isNaN(date.getTime()) ? null : date;
    }

    // "UTC+05:30" for the browser's timezone.
    function tzLabel(date = new Date()) {
        const offset = -date.getTimezoneOffset();
        const sign = offset >= 0 ? "+" : "-";
        const abs = Math.abs(offset);
        return `UTC${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
    }

    // "2026-12-02 01:27:12.345" in local time.
    function precise(value, { ms = true } = {}) {
        const d = toDate(value);
        if (!d) return "";
        const base =
            `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
            `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
        return ms ? `${base}.${pad(d.getMilliseconds(), 3)}` : base;
    }

    // "2026-12-02 01:27:12 UTC+05:30", for tooltips and detail views.
    function preciseWithZone(value, options) {
        const d = toDate(value);
        return d ? `${precise(d, options)} ${tzLabel(d)}` : "";
    }

    // "45 s", "12 min", "3 h 5 min", "16 days".
    function duration(ms) {
        const s = Math.max(0, Math.round(ms / 1000));
        if (s < 60) return `${s} s`;
        const m = Math.floor(s / 60);
        if (m < 60) return `${m} min`;
        const h = Math.floor(m / 60);
        if (h < 48) return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
        return `${Math.floor(h / 24)} days`;
    }

    // "just now", "4 min ago", "16 days ago".
    function relative(value, now = Date.now()) {
        const d = toDate(value);
        if (!d) return "never";
        const diff = now - d.getTime();
        if (diff < 10000) return "just now";
        return `${duration(diff)} ago`;
    }

    window.LogShiftTime = { tzLabel, precise, preciseWithZone, duration, relative };
})();
