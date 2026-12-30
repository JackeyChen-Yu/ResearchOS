<script setup lang="ts">
import { computed } from 'vue'
import type { PdfLocation } from '../api'
import { excerptDisplay } from '../formulaMetadata'

const props = defineProps<{ location: PdfLocation; original?: boolean }>()
const parts = computed(() => excerptDisplay(props.location, props.original))
</script>

<template>
  <template v-if="parts.match">{{ parts.before }}<mark>{{ parts.match }}</mark>{{ parts.after }}</template>
  <template v-else>{{ parts.before }}</template>
</template>

<style scoped>
mark { background: color-mix(in srgb, #ffc340 46%, transparent); color: inherit; border-radius: 3px; }
</style>
