document.addEventListener("DOMContentLoaded", function () {
    // 1. Follow Toggle Logic
    const followIcon = document.getElementById("followToggle");
    if (followIcon) {
        let busy = false;  // ignore taps while a request is in flight, or a double tap toggles twice
        followIcon.addEventListener("click", function () {
            if (busy) return;
            busy = true;
            followIcon.style.opacity = "0.5";
            const username = followIcon.dataset.username;

            fetch(`/follow/${username}`, { method: "POST" })
                .then(res => res.json())
                .then(data => {
                    if (data.success) {
                        const requested = data.action === 'requested';
                        followIcon.dataset.following = data.is_following;
                        followIcon.dataset.requested = requested;
                        followIcon.textContent = data.is_following ? "person_remove" : requested ? "hourglass_top" : "person_add";
                        followIcon.title = data.is_following ? "Unfollow" : requested ? "Cancel follow request" : "Follow";
                        // Only this profile's follower count changes. following_count in the
                        // response is the viewer's own, so it must not touch this page.
                        document.getElementById("followerCount").textContent = data.follower_count;
                    } else {
                        alert(data.message || "Action failed");
                    }
                })
                .catch(() => alert("Something went wrong."))
                .finally(() => { busy = false; followIcon.style.opacity = ""; });
        });
    }
    // 2. Gallery Modal Logic
    const mediaTriggers = document.querySelectorAll('.media-trigger');
    const galleryModalBody = document.getElementById('galleryModalBody');
    const galleryModalEl = document.getElementById('galleryModal');

    if (galleryModalEl && galleryModalBody) {
        mediaTriggers.forEach(trigger => {
            trigger.addEventListener('click', function () {
                const type = this.getAttribute('data-type');
                const src = this.getAttribute('data-src');

                if (type === 'video') {
                    galleryModalBody.innerHTML = `
                        <video controls autoplay class="img-fluid rounded" style="max-height: 80vh;">
                            <source src="${src}" type="video/mp4">
                        </video>`;
                } else {
                    galleryModalBody.innerHTML = `
                        <img src="${src}" class="img-fluid rounded" style="max-height: 80vh;" alt="Preview">`;
                }
                bootstrap.Modal.getOrCreateInstance(galleryModalEl).show();
            });
        });

        // Clear content when modal is closed to stop video audio
        galleryModalEl.addEventListener('hidden.bs.modal', function () {
            galleryModalBody.innerHTML = '';
        });
    }

    // 3. Click popup for follower/following count
    const hoverElements = document.querySelectorAll(".hover-follow");
    hoverElements.forEach(elem => {
        elem.addEventListener("click", () => {
            const username = elem.dataset.username;
            const type = elem.dataset.type;
            openFollowModal(username, type);
        });
    });
});

// Modal function stays outside the DOMContentLoaded listener
function openFollowModal(username, type) {
    const url = type === 'followers' ? `/followers/${username}` : `/following/${username}`;

    fetch(url)
        .then(res => res.json())
        .then(data => {
            if (data.success) {
                const list = data.users;
                let html = '';
                if (list.length === 0) {
                    html = `<p class="text-muted">No ${type} yet.</p>`;
                } else {
                    html = '<ul class="list-group list-group-flush">';
                    list.forEach(u => {
                        html += `<li class="list-group-item"><a href="/${u}" class="text-decoration-none">${u}</a></li>`;
                    });
                    html += '</ul>';
                }
                document.getElementById('followModalLabel').textContent = type.charAt(0).toUpperCase() + type.slice(1);
                document.getElementById('followList').innerHTML = html;
                bootstrap.Modal.getOrCreateInstance(document.getElementById('followModal')).show();
            } else {
                alert("Could not load data.");
            }
        })
        .catch(() => alert("Server error"));
}