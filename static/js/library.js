// The library shelf: search as you type, and select books to move into a folder.
(function () {
  const search = document.getElementById("library-search");
  const selectButton = document.getElementById("select");

  // --- Search ---

  let pending;

  async function refresh() {
    pending?.abort();
    pending = new AbortController();
    const filters = new URLSearchParams(new FormData(search));
    const genre = new URLSearchParams(location.search).get("genre"); // It may have changed since the page loaded.
    if (genre) filters.set("genre", genre);
    else filters.delete("genre");
    for (const [key, value] of [...filters]) if (!value) filters.delete(key);
    if (filters.get("sort") === "added") filters.delete("sort"); // The default.
    const url = `${location.pathname}?${filters}`;
    try {
      const response = await fetch(url, { signal: pending.signal });
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const results = page.getElementById("results");
      if (!results) return location.assign(url); // Logged out, or the folder is gone.
      document.getElementById("results").replaceWith(results);
      history.replaceState(null, "", url);
      setSelecting(false);
    } catch (error) {
      if (error.name !== "AbortError") location.assign(url);
    }
  }

  if (search) {
    let timer;
    search.elements.q.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(refresh, 200);
    });
    search.elements.sort.addEventListener("change", refresh);
    search.addEventListener("submit", (event) => {
      event.preventDefault();
      clearTimeout(timer);
      refresh();
    });
  }

  // --- Selecting and moving books ---

  const boxes = () => [...document.querySelectorAll('#move input[name="book"]')];

  function setSelecting(on) {
    document.getElementById("results").classList.toggle("selecting", on);
    selectButton.setAttribute("aria-pressed", on);
    selectButton.textContent = on ? "Done" : "Select";
    if (!on) boxes().forEach((box) => { box.checked = false; });
    countPicked();
  }

  function countPicked() {
    const picked = boxes().filter((box) => box.checked).length;
    document.getElementById("picked").textContent = `${picked} selected`;
    document.getElementById("move-button").disabled = !picked;
  }

  selectButton?.addEventListener("click", () => {
    setSelecting(selectButton.getAttribute("aria-pressed") !== "true");
  });
  document.addEventListener("change", (event) => {
    if (event.target.name === "book") countPicked();
  });
  document.addEventListener("click", (event) => {
    if (event.target.id !== "select-all") return;
    const all = boxes();
    const tick = all.some((box) => !box.checked);
    all.forEach((box) => { box.checked = tick; });
    countPicked();
  });

  // Put the cursor in the name box when a folder dialog opens.
  document.addEventListener("shown.bs.modal", (event) => event.target.querySelector('[name="name"]')?.select());
})();
