// Reads ISBN barcodes from the camera, a photo or a typed number, and saves each book.
(function () {
  const $ = (id) => document.getElementById(id);
  const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

  // Some browsers have a barcode reader built in, but Safari doesn't. This one works the same
  // in all of them.
  const detector = new BarcodeDetectionAPI.BarcodeDetector({ formats: ["ean_13"] });
  let decoder = null;

  function loadDecoder() {
    decoder ??= BarcodeDetectionAPI.prepareZXingModule({ fireImmediately: true }).catch((error) => {
      decoder = null; // Lets the next attempt try again.
      throw error;
    });
    return decoder;
  }
  loadDecoder().catch(() => {}); // Get it ready early. Problems are reported when it's used.

  const DECODER_FAILED = "The barcode reader couldn't load. Check your internet connection and try again.";

  // --- Camera ---

  const REPEAT_DELAY = 3000; // Ignore a barcode until it has been out of view this long (ms).
  const lastSeen = new Map();
  let previousRead = null;
  let stream = null;

  function onBarcode(code) {
    const now = Date.now();
    const repeat = now - (lastSeen.get(code) ?? -Infinity) < REPEAT_DELAY;
    if (repeat) {
      lastSeen.set(code, now);
      return;
    }
    // Wait for two matching reads in a row, so one blurry frame can't add the wrong book.
    if (code !== previousRead) {
      previousRead = code;
      return;
    }
    lastSeen.set(code, now);
    submit(code);
  }

  async function startCamera() {
    showMessage("");
    if (!navigator.mediaDevices?.getUserMedia) {
      showMessage(
        "Browsers only allow the camera on a secure page. Open Thought at its https address, " +
        "or use a photo or type the ISBN instead."
      );
      return;
    }
    const button = $("camera-toggle");
    button.disabled = true;
    try {
      await loadDecoder().catch(() => { throw new Error(DECODER_FAILED); });
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment", width: { ideal: 1280 }, height: { ideal: 720 } },
      });
      stream.getVideoTracks()[0].addEventListener("ended", stopCamera); // Unplugged, or phone locked.
      $("camera").srcObject = stream;
      showCamera(true);
      await $("camera").play();
      readFrames(stream);
    } catch (error) {
      stopCamera();
      showMessage(
        {
          NotAllowedError: "The camera is blocked. Allow it for this site in your browser settings, then try again.",
          NotFoundError: "No camera was found. Use a photo or type the ISBN instead.",
        }[error.name] ??
          (error.message === DECODER_FAILED
            ? DECODER_FAILED
            : "The camera couldn't start. Close other apps that may be using it, then try again.")
      );
    } finally {
      button.disabled = false;
    }
  }

  async function readFrames(current) {
    while (stream === current) {
      try {
        const [barcode] = await detector.detect($("camera"));
        if (barcode && stream === current) onBarcode(barcode.rawValue);
      } catch {
        // The picture isn't ready yet. Try the next one.
      }
      await new Promise((resolve) => setTimeout(resolve, 100));
    }
  }

  function stopCamera() {
    stream?.getTracks().forEach((track) => track.stop());
    stream = null;
    previousRead = null;
    $("camera").srcObject = null;
    showCamera(false);
  }

  function showCamera(on) {
    $("camera").hidden = !on;
    $("camera-hint").hidden = on;
    $("viewfinder").classList.toggle("live", on);
    $("camera-toggle").textContent = on ? "Stop camera" : "Start camera";
  }

  $("camera-toggle").addEventListener("click", () => (stream ? stopCamera() : startCamera()));

  // --- Photo and typed ISBN ---

  $("photo").addEventListener("change", async (event) => {
    const [file] = event.target.files;
    event.target.value = ""; // Lets the same photo be picked again.
    if (!file) return;
    showMessage("");
    stopCamera();
    try {
      await loadDecoder();
    } catch {
      showMessage(DECODER_FAILED);
      return;
    }
    const [barcode] = await detector.detect(file).catch(() => []);
    if (barcode) submit(barcode.rawValue);
    else showMessage("No barcode was found in that photo. Try a closer, sharper one with the whole barcode in view.");
  });

  $("isbn-form").addEventListener("submit", (event) => {
    event.preventDefault();
    submit($("isbn").value.trim());
    $("isbn").value = "";
    $("isbn").focus();
  });

  // --- Saving and showing results ---

  const LABELS = {
    added: ["Added", "text-bg-success"],
    duplicate: ["Already have it", "text-bg-secondary"],
    not_found: ["Not found", "text-bg-warning"],
    invalid: ["Not an ISBN", "text-bg-warning"],
    error: ["Not saved", "text-bg-danger"],
  };
  let addedCount = 0;

  async function submit(isbn) {
    const row = document.createElement("li");
    $("nothing-yet").hidden = true;
    $("scanned").prepend(row);
    await save(isbn, row);
  }

  async function save(isbn, row) {
    render(row, { isbn, message: "Looking it up…" });
    let result;
    try {
      const response = await fetch($("scanned").dataset.url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
        body: JSON.stringify({ isbn, folder_id: $("folder")?.value }),
      });
      // Anything that isn't JSON is the login page or an expired form, and reloading sorts both out.
      result = await response.json().catch(() => ({ message: "You may have been logged out. Reload the page and try again." }));
      if (!result.status) result = { status: "error", message: result.error || result.message };
    } catch {
      result = { status: "error", message: "Couldn't reach Thought. Check your connection and try again." };
    }
    if (result.status === "added") {
      addedCount += 1;
      $("added-count").textContent = `${addedCount} added`;
    }
    signal(result.status === "added");
    render(row, { isbn, ...result }, () => save(isbn, row));
  }

  // Text is always set with textContent, because titles come from a site anyone can edit.
  function render(row, book, retry) {
    row.replaceChildren();

    const cover = element("span", "cover");
    cover.append(element("span", "cover-drawn tone-0"));
    if (book.cover_url) {
      const image = element("img");
      image.alt = "";
      image.src = book.cover_url;
      cover.append(image);
    }

    const text = element("div", "scanned-text");
    const title = element(book.title ? "a" : "div", "fw-semibold", book.title || book.isbn);
    if (book.title) title.href = book.url;
    text.append(title);
    text.append(element("div", "small text-body-secondary", book.message ?? [book.authors || "Author unknown", book.genre].filter(Boolean).join(" · ")));

    row.append(cover, text);
    if (book.status === "not_found") {
      const link = element("a", "btn btn-sm btn-outline-dark rounded-pill", "Add by hand");
      link.href = book.url;
      link.target = "_blank"; // Keeps this page, and its camera, open.
      row.append(link);
    } else if (book.status === "error") {
      const button = element("button", "btn btn-sm btn-outline-dark rounded-pill", "Try again");
      button.type = "button";
      button.addEventListener("click", retry);
      row.append(button);
    }
    if (book.status) {
      const [label, colour] = LABELS[book.status];
      row.append(element("span", `badge ${colour}`, label));
    }
  }

  function element(tag, className = "", text = "") {
    const node = document.createElement(tag);
    node.className = className;
    node.textContent = text;
    return node;
  }

  function showMessage(text) {
    $("scanner-message").textContent = text;
    $("scanner-message").hidden = !text;
  }

  // A high beep for a new book and a low one for anything else, so you can keep your eyes
  // on the pile instead of the screen.
  let audio;
  document.addEventListener("click", () => { audio ??= new AudioContext(); }, { once: true });

  function signal(success) {
    navigator.vibrate?.(success ? 80 : [60, 60, 60]);
    if (!audio) return;
    const tone = audio.createOscillator();
    const volume = audio.createGain();
    tone.frequency.value = success ? 880 : 260;
    volume.gain.value = 0.08;
    tone.connect(volume).connect(audio.destination);
    tone.start();
    tone.stop(audio.currentTime + (success ? 0.12 : 0.25));
  }
})();
