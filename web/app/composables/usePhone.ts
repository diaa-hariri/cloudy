// Whether the window is phone-sized (below Tailwind's `sm`, 640 px): for layout choices CSS alone cannot make
// (which component to render), e.g. Drive's folders as rows on phones (design 07-drive-fichiers).
export const usePhone = () => useMediaQuery('(max-width: 639.98px)')
