document.addEventListener('DOMContentLoaded', () => {
    const chatBox = document.getElementById("chat-box");
    const chatInput = document.getElementById("chatInput");
    const chatForm = document.getElementById("chat-form");
    const statusText = document.getElementById("status-text");

    let lastMessageId = null;
    let isPolling = false;
    let pollAgain = false;   // something was sent while a poll was already on its way
    let offline = false;
    let sealed = null;   // the conversation key, once both people have encryption and this browser is unlocked
    let mustSeal = false;
    const lockBox = document.getElementById("e2e-box");

    // Fills a bubble with a message's text, opening it first if it was sealed.
    function putText(el, msg) {
        if (!msg.enc) { el.innerText = msg.message; return; }
        el.innerText = "🔒 Encrypted message";
        el.classList.add("opacity-75");
        if (!window.E2E) return;
        E2E.openFrom(RECIPIENT, msg).then(text => {
            if (text === null) return;
            el.innerText = text;
            el.classList.remove("opacity-75");
        });
    }

    async function setUpSealing() {
        if (!window.E2E || !lockBox) return;
        const [st, peer] = await Promise.all([E2E.status(), E2E.api(`/api/e2e/key/${encodeURIComponent(RECIPIENT)}`)]);
        const note = (icon, html) => {
            lockBox.innerHTML = `<div class="small text-body-secondary d-flex align-items-center gap-1 px-1 pb-2"><span class="material-symbols-outlined fs-6">${icon}</span><span>${html}</span></div>`;
        };
        const who = MiniMD.esc(OTHER_NAME, true);
        mustSeal = st !== "off" && peer.on;
        if (st === "unlocked" && peer.on) {
            sealed = await E2E.conversation(RECIPIENT);
            note("lock", `End-to-end encrypted. <a href="#" id="safety-link">Safety number</a>`);
            document.getElementById("safety-link").onclick = e => {
                e.preventDefault();
                alert(`Safety number for you and ${OTHER_NAME}:\n\n${sealed.safety}\n\nCompare it with theirs, in person or on a call. If the numbers match, nobody swapped a key in between.`);
            };
            E2E.migrate().catch(() => {});
        } else if (mustSeal) {
            chatInput.disabled = true;
            chatInput.placeholder = "Unlock encryption to send";
            E2E.gate(lockBox, () => { chatInput.disabled = false; chatInput.placeholder = "Type your message..."; setUpSealing().then(() => pollMessages(true)); },
                     "Unlock to read and send encrypted messages.");
        } else if (st === "off" && peer.on) {
            note("lock_open", `Not encrypted. ${who} has encryption on; <a href="/settings/encryption">turn it on</a> to seal this conversation.`);
        } else if (st !== "off" && !peer.on) {
            note("lock_open", `Not encrypted: ${who} hasn't turned on encryption yet.`);
        }
    }

    function appendMessage(msg, prepend = false) {
        if (document.getElementById(`msg-${msg._id}`)) return;
        const isSent = msg.sender === CURRENT_USER;
        const msgWrapper = document.createElement("div");
        msgWrapper.classList.add("d-flex", "flex-column", "mb-3", "message-wrapper");
        msgWrapper.style.alignItems = isSent ? "flex-end" : "flex-start";
        msgWrapper.id = `msg-${msg._id}`;

        const bubbleContainer = document.createElement("div");
        bubbleContainer.classList.add("d-flex", "align-items-center", "w-100");
        bubbleContainer.style.flexDirection = isSent ? "row-reverse" : "row";

        const bubble = document.createElement("div");
        bubble.classList.add("message-bubble", isSent ? "msg-sent" : "msg-received");
        if (msg.story) {
            // Story reply or share: a small card linking to the story (it stops working after 24 hours)
            const card = document.createElement("a");
            card.className = "story-ref d-flex align-items-center gap-1 small mb-1";
            card.href = `/stories/${encodeURIComponent(msg.story.owner)}#s-${msg.story.story_id}`;
            const icon = document.createElement("span");
            icon.className = "material-symbols-outlined fs-6";
            icon.innerText = msg.story.kind === "share" ? "send" : "reply";
            const label = document.createElement("span");
            label.innerText = msg.story.kind === "share"
                ? `${msg.story.owner}'s story`
                : (isSent ? `Replied to ${msg.story.owner}'s story` : "Replied to your story");
            card.append(icon, label);
            bubble.appendChild(card);
            if (msg.story.kind !== "share") {
                const text = document.createElement("div");
                putText(text, msg);
                bubble.appendChild(text);
            }
        } else if (msg.post) {
            const card = document.createElement("a");
            card.className = "story-ref d-block small";
            card.href = `/post/${encodeURIComponent(msg.post.post_id)}`;
            const by = document.createElement("div");
            by.className = "opacity-75";
            by.innerText = `${msg.post.author}'s post`;
            const title = document.createElement("div");
            title.className = "fw-semibold";
            title.innerText = msg.post.title || "Untitled";
            card.append(by, title);
            bubble.appendChild(card);
        } else {
            putText(bubble, msg);
        }

        const actions = document.createElement("div");
        actions.classList.add("message-actions");

        if (isSent) {
            const deleteIcon = document.createElement("span");
            deleteIcon.classList.add("material-symbols-outlined", "action-icon");
            deleteIcon.innerText = "delete";
            deleteIcon.title = "Delete message";
            deleteIcon.onclick = () => deleteMessage(msg._id);
            actions.appendChild(deleteIcon);
        } else {
            const reactIcon = document.createElement("span");
            reactIcon.classList.add("material-symbols-outlined", "action-icon");
            reactIcon.innerText = "add_reaction";
            reactIcon.title = "React";
            reactIcon.onclick = () => toggleEmojiPicker(msg._id, reactIcon);
            actions.appendChild(reactIcon);
        }

        bubbleContainer.appendChild(bubble);
        bubbleContainer.appendChild(actions);

        const meta = document.createElement("div");
        meta.classList.add("msg-meta");
        meta.innerText = msg.timestamp;

        msgWrapper.appendChild(bubbleContainer);
        msgWrapper.appendChild(meta);

        // Render existing reactions
        if (msg.reactions && Object.keys(msg.reactions).length > 0) {
            const reactionList = document.createElement("div");
            reactionList.classList.add("d-flex", "gap-1", "mt-1");
            for (const [emoji, users] of Object.entries(msg.reactions)) {
                const badge = document.createElement("span");
                badge.classList.add("badge", "bg-body-tertiary", "text-body", "border", "rounded-pill");
                badge.innerText = `${emoji} ${users.length}`;
                reactionList.appendChild(badge);
            }
            msgWrapper.appendChild(reactionList);
        }

        if (prepend) {
            chatBox.prepend(msgWrapper);
        } else {
            chatBox.appendChild(msgWrapper);
            chatBox.scrollTop = chatBox.scrollHeight;
        }
    }

    async function deleteMessage(msgId) {
        if (!confirm("Are you sure you want to delete this message?")) return;
        try {
            const res = await fetch(`/deletemsg?msg_id=${msgId}&ajax=true`);
            const data = await res.json();
            if (data.success) {
                document.getElementById(`msg-${msgId}`).remove();
            }
        } catch (e) {
            console.error("Delete failed", e);
        }
    }

    async function reactToMessage(msgId, emoji) {
        try {
            const res = await fetch("/api/message/react", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ message_id: msgId, emoji: emoji })
            });
            const data = await res.json();
            if (data.success) {
                // For simplicity, just poll to refresh the message state
                pollMessages(true);
            }
        } catch (e) {
            console.error("Reaction failed", e);
        }
    }

    function toggleEmojiPicker(msgId, targetEl) {
        const emojis = ['👍', '❤️', '😂', '😮', '😢', '🔥'];
        const picker = document.createElement("div");
        picker.classList.add("card", "shadow", "p-2", "position-absolute");
        picker.style.zIndex = "1000";
        picker.style.bottom = "100%";

        emojis.forEach(e => {
            const btn = document.createElement("span");
            btn.innerText = e;
            btn.style.cursor = "pointer";
            btn.style.fontSize = "1.5rem";
            btn.classList.add("p-1");
            btn.onclick = () => {
                reactToMessage(msgId, e);
                picker.remove();
            };
            picker.appendChild(btn);
        });

        targetEl.parentElement.appendChild(picker);
        // Close picker when clicking outside
        setTimeout(() => {
            document.addEventListener('click', function closePicker(event) {
                if (!picker.contains(event.target)) {
                    picker.remove();
                    document.removeEventListener('click', closePicker);
                }
            }, { capture: true });
        }, 0);
    }

    async function pollMessages(force = false) {
        if (isPolling && !force) return;
        isPolling = true;
        try {
            const url = lastMessageId && !force
                ? `/api/messages?with=${encodeURIComponent(RECIPIENT)}&after=${lastMessageId}`
                : `/api/messages?with=${encodeURIComponent(RECIPIENT)}`;

            const res = await fetch(url);
            const messages = await res.json();

            if (Array.isArray(messages) && messages.length > 0) {
                if (force) chatBox.innerHTML = "";
                messages.forEach(msg => appendMessage(msg));
                lastMessageId = messages[messages.length - 1]._id;
            }
            if (offline) { offline = false; showPresence(); }
        } catch (e) {
            console.error("Polling failed", e);
            offline = true;
            statusText.innerText = "Connection lost...";
        } finally {
            isPolling = false;
            if (pollAgain) { pollAgain = false; pollMessages(); }
        }
    }

    // When the other person was last here.
    async function showPresence() {
        try {
            const res = await fetch(`/api/user/${encodeURIComponent(OTHER_NAME)}/status`);
            if (res.ok && !offline) statusText.innerText = (await res.json()).text;
        } catch (e) {
            console.error("Presence check failed", e);
        }
    }

    chatForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const message = chatInput.value.trim();
        if (!message) return;

        if (mustSeal && !sealed) return;
        chatInput.value = "";
        const notSent = why => {
            if (!chatInput.value) chatInput.value = message;
            alert(why || "Your message wasn't sent. Try again.");
        };
        try {
            const body = sealed ? { recipient: RECIPIENT, enc: await E2E.sealFor(RECIPIENT, message) }
                                : { recipient: RECIPIENT, message: message };
            const res = await fetch("/api/messages/send", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(body)
            });
            const data = await res.json();
            if (!data.success) return notSent(data.error);
            // Fetch it back rather than adding it here, so anything they sent meanwhile lands in order.
            pollAgain = isPolling;
            pollMessages();
        } catch (e) {
            console.error("Send failed", e);
            notSent();
        }
    });

    setUpSealing().catch(e => console.error("Encryption check failed", e)).finally(() => {
        pollMessages();
        setInterval(pollMessages, 3000);
        setInterval(showPresence, 15000);
    });
});
