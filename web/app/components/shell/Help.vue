<script setup lang="ts">
// Help and keyboard shortcuts (design 76-aide-raccourcis); "?" opens it outside text fields.
const { t } = useI18n()
const { help } = useShellDialogs()
const mod = ref('Ctrl')
onMounted(() => (mod.value = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘' : 'Ctrl'))
defineShortcuts({ '?': () => (help.value = true) })

const sections = computed(() => [
  {
    title: t('shell.shortcuts.general'),
    rows: [
      [[mod.value, 'K'], t('shell.shortcuts.search')],
      [[mod.value, 'J'], t('shell.shortcuts.palette')],
      [['?'], t('shell.shortcuts.help')],
      [['Esc'], t('shell.shortcuts.close')],
    ],
  },
  {
    title: t('shell.shortcuts.selection'),
    rows: [
      [[mod.value, 'A'], t('shell.shortcuts.selectAll')],
      [['Esc'], t('shell.shortcuts.clearSelection')],
      [[t('shell.shortcuts.delKey')], t('shell.shortcuts.trash')],
      [['F2'], t('shell.shortcuts.rename')],
    ],
  },
  {
    title: t('shell.shortcuts.viewer'),
    rows: [
      [['←', '→'], t('shell.shortcuts.previousNext')],
      [['I'], t('shell.shortcuts.info')],
      [['F'], t('shell.shortcuts.favorite')],
      [[t('shell.shortcuts.delKey')], t('shell.shortcuts.trash')],
    ],
  },
])
</script>

<template>
  <UModal v-model:open="help" :title="t('shell.help')" :ui="{ content: 'sm:max-w-2xl rounded-[24px]' }">
    <template #body>
      <div class="grid gap-6 sm:grid-cols-2">
        <section v-for="s in sections" :key="s.title">
          <h3 class="mb-2 text-[11.5px] font-semibold uppercase tracking-[0.08em] text-(--ui-text-dimmed)">{{ s.title }}</h3>
          <dl class="divide-y divide-(--ui-border)">
            <div v-for="(r, i) in s.rows" :key="i" class="flex items-center justify-between gap-4 py-2 text-sm">
              <dt>{{ r[1] }}</dt>
              <dd class="flex shrink-0 gap-1"><UKbd v-for="k in (r[0] as string[])" :key="k">{{ k }}</UKbd></dd>
            </div>
          </dl>
        </section>
        <section>
          <h3 class="mb-2 text-[11.5px] font-semibold uppercase tracking-[0.08em] text-(--ui-text-dimmed)">{{ t('shell.shortcuts.more') }}</h3>
          <p class="text-sm text-(--ui-text-muted)">{{ t('shell.shortcuts.moreText') }}</p>
          <UButton to="/account?tab=preferences" color="neutral" variant="soft" class="mt-3" @click="help = false">{{ t('account.tabs.preferences') }}</UButton>
        </section>
      </div>
    </template>
  </UModal>
</template>
