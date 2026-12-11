// The Console and Keycloak share the public gateway. Ask only on the sign-in
// form, including when Keycloak renders it again after invalid credentials.
document.addEventListener("DOMContentLoaded", async () => {
    const label = document.querySelector('#kc-form-login label[for="password"]');
    if (!label) return;

    try {
        const response = await fetch("/setup/install-password", {
            credentials: "omit",
            cache: "no-store",
        });
        if (response.ok && await response.json() === true) {
            label.textContent = "Temporary install password";
        }
    } catch {
        // Sign-in remains usable if the Console is unavailable.
    }
});
