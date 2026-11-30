        // Theme toggle: switches Bootstrap's colour mode in place and remembers it in the session
        const themeToggle = document.getElementById('theme-toggle');
        const root = document.documentElement;

        if (themeToggle) {
            themeToggle.addEventListener('click', () => {
                const newTheme = root.getAttribute('data-bs-theme') === 'dark' ? 'light' : 'dark';
                root.setAttribute('data-bs-theme', newTheme);
                document.body.classList.toggle('dark-mode', newTheme === 'dark');
                themeToggle.textContent = newTheme === 'dark' ? 'light_mode' : 'dark_mode';
                fetch('/save_theme', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json'
                    },
                    body: JSON.stringify({ theme: newTheme })
                }).then(() => {
                    // Charts read their colours once on load, so redraw them
                    if (document.querySelector('canvas')) location.reload();
                });
            });
        }
