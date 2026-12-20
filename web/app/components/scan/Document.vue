<script setup lang="ts">
import type { LinkedDocument } from '~/utils/scanprefill'

// A Drive document linked to an appointment or a reminder (D-192). Each viewer sees it through their own Drive
// access: deleted, in the trash or not shared with them, it shows as unavailable without its name. Opening it goes
// to Drive's preview; removing the link never touches the file.
defineProps<{ document: LinkedDocument | null; pending?: string | null; linking?: boolean; removable?: boolean }>()
const emit = defineEmits<{ remove: [] }>()
const f = useFormat()
</script>

<template>
  <div v-if="document || pending" class="flex items-center gap-3 rounded-2xl border border-(--ui-border) p-2.5 text-sm">
    <span class="flex size-11 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-(--ui-bg-elevated)">
      <img v-if="document?.available && document.thumb" :src="document.thumb" alt="" class="size-full object-cover">
      <UIcon v-else :name="document && !document.available ? 'i-lucide-file-x' : document?.content_type === 'application/pdf' || pending ? 'i-lucide-file-text' : 'i-lucide-file-image'" class="size-5 text-(--ui-text-muted)" />
    </span>
    <span class="min-w-0 flex-1">
      <template v-if="document?.available">
        <span class="block truncate font-medium text-(--ui-text-highlighted)"><bdi>{{ document.name }}</bdi></span>
        <span class="block text-[12.5px] text-(--ui-text-muted)">{{ $t('scan.inDrive') }}<template v-if="document.size"> · {{ f.bytes(document.size) }}</template></span>
      </template>
      <template v-else-if="document">
        <span class="block font-medium text-(--ui-text-highlighted)">{{ $t('scan.docUnavailable') }}</span>
        <span class="block text-[12.5px] text-(--ui-text-muted)">{{ $t('scan.docUnavailableHint') }}</span>
      </template>
      <template v-else>
        <span class="block truncate font-medium text-(--ui-text-highlighted)">{{ linking ? $t('scan.linkedFromDrive') : $t('scan.originalPending') }}</span>
        <span class="block truncate text-[12.5px] text-(--ui-text-muted)"><bdi>{{ pending }}</bdi></span>
      </template>
    </span>
    <UButton
      v-if="document?.available"
      size="sm"
      color="neutral"
      variant="outline"
      icon="i-lucide-external-link"
      :to="{ path: document.parent_id ? `/drive/folders/${document.parent_id}` : '/drive', query: { preview: document.id } }"
      :aria-label="$t('scan.openInDriveOf', { name: document.name })"
    >{{ $t('scan.openInDrive') }}</UButton>
    <UButton v-if="removable" size="sm" color="neutral" variant="ghost" icon="i-lucide-unlink" :aria-label="$t('scan.unlink')" @click="emit('remove')" />
  </div>
</template>
