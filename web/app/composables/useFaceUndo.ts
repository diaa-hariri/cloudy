// A People change (assignment, drawn face, "not a face", merge, cover) reported with an Undo button for a few
// seconds; the server keeps the undo for 15 minutes in its database.
export function useFaceUndo() {
  const lens = useLens()
  const toast = useToast()
  const errorText = useErrorText()
  const { t } = useI18n()
  return (title: string, token: string, after?: () => void) => {
    toast.add({
      title,
      color: 'success',
      duration: 8000,
      actions: [
        {
          label: t('lens.faces.undo'),
          icon: 'i-lucide-undo-2',
          color: 'neutral',
          variant: 'outline',
          onClick: async () => {
            try {
              await lens.undoFaces(token)
              toast.add({ title: t('lens.faces.undone'), color: 'neutral' })
              lens.changed()
              after?.()
            } catch (e) {
              toast.add({ title: errorText(e), color: 'error' })
            }
          },
        },
      ],
    })
  }
}
