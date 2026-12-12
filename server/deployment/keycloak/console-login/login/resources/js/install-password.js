// The Console and Keycloak share the public gateway. Ask only on the sign-in
// form, including when Keycloak renders it again after invalid credentials.
document.addEventListener("DOMContentLoaded", async () => {
    const label = document.querySelector('#kc-form-login label[for="password"]');


    try {
        const response = await fetch("/setup/install-password", {
            credentials: "omit",
            cache: "no-store",
        });
        const form = document.querySelector('#kc-content');
        if (form && response.headers.get('X-RokoRAG-Help') === '/static/wslc-help/recover.html') {
            const help = document.createElement('a');
            help.href = '/static/wslc-help/recover.html';
            help.textContent = 'Help with administrator sign-in';
            help.target = '_blank';
            help.rel = 'noopener';
            form.append(help);
        }
        if (label && response.ok && await response.json() === true) {
            label.textContent = "Temporary install password";
        }
    } catch {
        // Sign-in remains usable if the Console is unavailable.
    }
});
