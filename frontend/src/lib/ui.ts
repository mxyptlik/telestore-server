export function applyAnimatedEntrance() {
  const reduceMotion =
    document.documentElement.dataset.reducedMotion === 'true' ||
    window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const nodes = document.querySelectorAll('.animate');

  if (reduceMotion) {
    nodes.forEach((node) => (node as Element).classList.add('is-visible'));
    return;
  }

  nodes.forEach((node, index) => {
    window.setTimeout(() => {
      (node as Element).classList.add('is-visible');
    }, index * 80);
  });
}

export function setCopiedState(button: HTMLButtonElement | null, defaultText = 'Copy'): void {
  if (!button) {
    return;
  }

  button.textContent = 'Copied \u2713';
  button.classList.add('copied');

  window.setTimeout(() => {
    button.textContent = defaultText;
    button.classList.remove('copied');
  }, 2000);
}
