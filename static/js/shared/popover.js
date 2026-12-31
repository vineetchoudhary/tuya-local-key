// Popover.

// Puts a fixed popover below its button, or above it when there's no room below.
function placePopover(popover, button) {
  // Refresh temporarily hides the device view. Measuring its hidden anchor
  // would place the popover at the viewport origin until the next interaction.
  if (popover.classList.contains("hidden") || !button || !button.getClientRects().length) return;
  const anchor = button.getBoundingClientRect();
  const { width, height } = popover.getBoundingClientRect();
  const left = Math.max(16, Math.min(anchor.right - width, innerWidth - width - 16));
  let top = anchor.bottom + 8;
  if (top + height > innerHeight - 16 && anchor.top - height - 8 >= 16) top = anchor.top - height - 8;
  popover.style.left = `${left}px`;
  popover.style.top = `${Math.max(16, Math.min(top, innerHeight - height - 16))}px`;
}

export { placePopover };
