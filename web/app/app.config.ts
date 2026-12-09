export default defineAppConfig({
  ui: {
    colors: { primary: 'cloudy', neutral: 'stratus' },
    button: { slots: { base: 'font-medium' } },
    // Full-strength text: the default 90 % opacity drops alert descriptions below 4.5:1 contrast.
    alert: { slots: { description: 'opacity-100' } },
    // Dialogs dim and soften the page behind them (designs 51, 53).
    modal: { slots: { overlay: 'bg-(--cloudy-scrim) backdrop-blur-[3px]' } },
    slideover: { slots: { overlay: 'bg-(--cloudy-scrim) backdrop-blur-[2px]' } },
  },
})
