<script setup lang="ts">
import { WifiOff } from 'lucide-vue-next'
import type { RecoveryText } from '../desktopSession'

defineProps<{ entries: RecoveryText[]; settingsChanged: boolean }>()
</script>

<template>
  <main class="recovery">
    <section class="card">
      <div class="card-header">
        <div class="card-icon"><WifiOff :size="18" /></div>
        <h1>本机服务已断开</h1>
      </div>
      <div class="form-content">
        <p v-if="entries.length" role="alert">下方内容只保留在当前窗口。请先复制需要的文字，再退出并重新打开 ResearchOS。</p>
        <p v-else role="alert">请退出并重新打开 ResearchOS。</p>
        <p class="muted">打开后请检查保存状态和研究历史。断开前提交的请求可能已执行，应用不会自动重试。</p>
        <p v-if="settingsChanged" class="notice">未保存的连接设置已清除。重新打开后请检查设置。</p>
        <label v-for="(entry, index) in entries" :key="index">{{ entry.label }}
          <textarea readonly :value="entry.text" placeholder="此项已清空，尚未确认保存。" :rows="entry.text.length > 180 ? 7 : 3"
            @focus="($event.target as HTMLTextAreaElement).select()"></textarea>
        </label>
      </div>
    </section>
  </main>
</template>

<style scoped>
.recovery { height: 100dvh; overflow-y: auto; padding: clamp(12px, 5vw, 52px); }
.card { max-width: 720px; margin: auto; overflow-wrap: anywhere; }
h1 { font-size: 21px; }
p { margin: 0; line-height: 1.55; }
label { display: grid; gap: 8px; }
textarea { cursor: text; user-select: text; resize: vertical; font-weight: 400; }
</style>
