/*
 * Sign-in timeout: tells the server which requests follow real use of the
 * page (background refreshes don't count), and sends the page to the login
 * screen once the server says the session has ended.
 */
(function () {
    "use strict";

    let used = false;
    let leaving = false;

    ["pointerdown", "keydown", "wheel", "touchmove"].forEach(type =>
        window.addEventListener(type, () => { used = true; }, { capture: true, passive: true }));

    const originalFetch = window.fetch.bind(window);

    window.fetch = async function (input, init) {
        const request = new Request(input, init);
        if (new URL(request.url).origin !== location.origin) return originalFetch(request);

        if (used) {
            request.headers.set("X-LogShift-Active", "1");
            used = false;
        }

        const response = await originalFetch(request);
        if (response.headers.get("X-LogShift-Signed-Out") && !leaving) {
            leaving = true;
            location.reload();  // The server redirects to login and back here.
        }
        return response;
    };
})();
