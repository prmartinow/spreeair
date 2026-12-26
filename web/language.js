// Shared by the live sign-in form and hotline. Keep only the UI language.
(() => {
  const picker = document.getElementById("language");
  const key = "spreeair.live.language";
  // A fresh visit starts in English. Only an explicit German choice is restored.
  const perSession = picker.hasAttribute("data-session-language");
  let saved = "";
  try {
    saved = perSession ? document.documentElement.dataset.language : localStorage.getItem(key);
  } catch { /* Storage may be disabled. Switching still works on this page. */ }
  picker.value = saved === "de" ? "de" : "en";

  // The gate supplies a fixed English message. Never read or change the code.
  const alert = document.getElementById("error");
  const errors = {
    "That code didn’t match. Please try again.": "Der Code stimmt nicht. Bitte versuche es erneut.",
    "Too many attempts. Try again in a minute.": "Zu viele Versuche. Bitte warte eine Minute.",
    "Please use the entry form.": "Bitte nutze das Anmeldeformular.",
  };
  if (alert && Object.hasOwn(errors, alert.textContent)) {
    alert.dataset.en = alert.textContent;
    alert.textContent = errors[alert.textContent];
  }

  function render() {
    const lang = picker.value;
    document.documentElement.lang = lang;
    for (const [attribute, property] of [["en", "textContent"], ["aria", "ariaLabel"], ["placeholder", "placeholder"]]) {
      for (const node of document.querySelectorAll("[data-" + attribute + "]")) {
        const original = attribute + "Original";
        node.dataset[original] ??= node[property];
        node[property] = lang === "en" ? node.dataset[attribute] : node.dataset[original];
      }
    }
  }

  picker.addEventListener("change", () => {
    render();
    try { if (!perSession) localStorage.setItem(key, picker.value); } catch { /* Optional preference. */ }
  });
  render();
})();
