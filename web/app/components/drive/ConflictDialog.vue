<script setup lang="ts">
const uploads = useUploads()
const all = ref(false)
const open = computed(() => !!uploads.prompt.value)
function pick(choice: 'version' | 'rename' | 'skip') {
  uploads.answer(choice, all.value)
  all.value = false
}
</script>

<template>
  <UModal :open="open" :title="$t('drive.conflict.title')" :description="$t('drive.conflict.body', { name: uploads.prompt.value?.name })" :dismissible="false" :close="false">
    <template #body>
      <div class="space-y-2">
        <UButton block color="neutral" variant="outline" icon="i-lucide-file-plus-2" class="justify-start" @click="pick('version')">{{ $t('drive.conflict.version') }}</UButton>
        <UButton block color="neutral" variant="outline" icon="i-lucide-copy" class="justify-start" @click="pick('rename')">{{ $t('drive.conflict.rename') }}</UButton>
        <UButton block color="neutral" variant="ghost" icon="i-lucide-skip-forward" class="justify-start" @click="pick('skip')">{{ $t('drive.conflict.skip') }}</UButton>
        <UCheckbox v-model="all" :label="$t('drive.conflict.all')" class="pt-2" />
      </div>
    </template>
  </UModal>
</template>
