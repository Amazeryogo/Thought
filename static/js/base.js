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

// Videos load their first frame only when they come near the screen, so a
// gallery with hundreds of videos doesn't fetch them all at once.
(function () {
    const load = v => { v.preload = 'metadata'; v.src = v.dataset.lazySrc; delete v.dataset.lazySrc; };
    function watch(root) {
        const videos = (root || document).querySelectorAll('video[data-lazy-src]');
        if (!('IntersectionObserver' in window)) { videos.forEach(load); return; }
        const io = new IntersectionObserver(entries => entries.forEach(e => {
            if (e.isIntersecting) { load(e.target); io.unobserve(e.target); }
        }), {rootMargin: '300px'});
        videos.forEach(v => io.observe(v));
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => watch());
    else watch();
})();

// Show times stored as UTC (scheduled posts) in the reader's own timezone.
document.querySelectorAll('time.local-time').forEach(t => {
  const d = new Date(t.getAttribute('datetime'));
  if (!isNaN(d)) t.textContent = d.toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'});
});
