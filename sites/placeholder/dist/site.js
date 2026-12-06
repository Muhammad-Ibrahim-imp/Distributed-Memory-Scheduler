const terminal = document.querySelector("#terminal-animation");
const transcript = document.querySelector("#terminal-source").textContent;
const replay = document.querySelector("#replay");
const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
let typingTimer;

if ("IntersectionObserver" in window) {
  const sectionMotion = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      entry.target.classList.add("is-visible");
      sectionMotion.unobserve(entry.target);
    }
  }, { rootMargin: "0px 0px -8% 0px", threshold: .08 });
  document.querySelectorAll("[data-slide]").forEach(element => sectionMotion.observe(element));
}

function playTerminal() {
  clearTimeout(typingTimer);
  terminal.classList.remove("is-typing");
  if (reducedMotion.matches) {
    terminal.textContent = transcript;
    return;
  }

  const promptLength = transcript.indexOf(">") + 1;
  let position = promptLength;
  terminal.textContent = transcript.slice(0, position);
  terminal.classList.add("is-typing");

  function type() {
    position += 1;
    terminal.textContent = transcript.slice(0, position);
    if (position < transcript.length) {
      typingTimer = setTimeout(type, 25);
    } else {
      terminal.classList.remove("is-typing");
    }
  }

  typingTimer = setTimeout(type, 260);
}

replay.hidden = reducedMotion.matches;
replay.addEventListener("click", playTerminal);
reducedMotion.addEventListener("change", () => {
  replay.hidden = reducedMotion.matches;
  playTerminal();
});
playTerminal();
