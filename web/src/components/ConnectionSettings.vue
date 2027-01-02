<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { KeyRound, LibraryBig } from 'lucide-vue-next'
import { api, post, type ConnectionProfile } from '../api'

const props = defineProps<{ profile: ConnectionProfile }>()
const emit = defineEmits<{ update: [profile: ConnectionProfile] }>()
const provider = ref(props.profile.provider)
const address = ref('')
const model = ref('')
const key = ref('')
const discardedKey = ref(false)
const arxiv = ref(true)
const openalex = ref(false)
const openalexKey = ref('')
const removeKey = ref(false)
const removeOpenAlexKey = ref(false)
const models = ref<string[]>([])
const busy = ref(false)
const error = ref('')
const status = ref('')
type CheckResult = { message: string; failed: boolean }
const results = ref<Partial<Record<'models' | 'research' | 'arxiv' | 'openalex', CheckResult>>>({})

// Match the server's credential reuse rule, including its handling of trailing slashes.
function endpoint(url: string) {
  return (url ?? '').trim().replace(/\/+$/, '')
}
const endpointChanged = computed(() => provider.value !== props.profile.provider ||
  endpoint(address.value) !== endpoint(props.profile.base_url))
watch([provider, () => endpoint(address.value)], () => {
  if (key.value) discardedKey.value = true
  key.value = ''
  removeKey.value = false
  models.value = []
  results.value = {}
  if (!busy.value) status.value = error.value = ''
}, { flush: 'sync' })

watch(() => props.profile, profile => {
  provider.value = profile.provider
  address.value = profile.base_url
  model.value = profile.model
  arxiv.value = profile.arxiv_enabled
  openalex.value = profile.openalex_enabled
  key.value = openalexKey.value = ''
  discardedKey.value = false
  models.value = []
  results.value = {}
  removeKey.value = removeOpenAlexKey.value = false
}, { immediate: true })

const changed = computed(() => provider.value !== props.profile.provider || address.value.trim() !== props.profile.base_url
  || model.value.trim() !== props.profile.model || arxiv.value !== props.profile.arxiv_enabled
  || openalex.value !== props.profile.openalex_enabled || !!key.value
  || !!openalexKey.value || removeKey.value || removeOpenAlexKey.value)

const form = ref<HTMLFormElement>()
function saveIfReady() {
  if (props.profile.editable && changed.value && !busy.value && (arxiv.value || openalex.value)) {
    form.value?.requestSubmit()
  }
}
defineExpose({ editing: computed(() => changed.value || busy.value), changed, busy, saveIfReady })

function preset() {
  address.value = provider.value === 'deepseek' ? 'https://api.deepseek.com' : ''
  model.value = ''
}

async function perform(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  error.value = status.value = ''
  try { await action() }
  catch (reason) { error.value = (reason as Error).message }
  finally { busy.value = false }
}

function save() {
  return perform(async () => {
    const result = await api<ConnectionProfile>('/api/preferences', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        provider: provider.value, base_url: address.value.trim(), model: model.value.trim(),
        arxiv_enabled: arxiv.value, openalex_enabled: openalex.value,
        api_key: removeKey.value ? '' : key.value.trim() || undefined,
        openalex_key: removeOpenAlexKey.value ? '' : openalexKey.value.trim() || undefined,
      }),
    })
    emit('update', result)
    status.value = '设置已保存'
  })
}

function importLegacy() {
  return perform(async () => {
    emit('update', await post<ConnectionProfile>('/api/preferences/import'))
    status.value = '旧配置已导入'
  })
}

function check(kind: 'models' | 'research' | 'arxiv' | 'openalex') {
  return perform(async () => {
    delete results.value[kind]
    try {
      const result = await post<{ message: string, models?: string[] }>('/api/preferences/check/' + kind)
      if (kind === 'models') models.value = result.models ?? []
      results.value[kind] = { message: result.message, failed: false }
    } catch (reason) {
      results.value[kind] = { message: (reason as Error).message, failed: true }
    }
  })
}
</script>

<template>
  <form ref="form" class="settings-stack" :aria-busy="busy" @submit.prevent="save">
    <p v-if="profile.storage_error" class="notice danger" role="alert">{{ profile.storage_error }}</p>
    <p v-if="!profile.editable" class="notice">浏览器使用启动配置。请在 macOS 客户端修改连接。</p>
    <section v-if="profile.legacy_available" class="notice import-row">
      <span>可从旧配置导入 API Key。</span>
      <button type="button" class="button secondary compact" :disabled="busy || changed" @click="importLegacy">导入旧配置</button>
    </section>
    <section class="card">
      <div class="card-header"><div class="card-icon"><KeyRound :size="18" /></div><h2>模型连接</h2></div>
      <div class="form-content">
        <div class="settings-fields">
          <label>服务商
            <select v-model="provider" :disabled="busy || !profile.editable" @change="preset">
              <option value="deepseek">DeepSeek</option>
              <option value="compatible">OpenAI 兼容服务</option>
            </select>
          </label>
          <label>API 地址
            <input v-model="address" type="url" required placeholder="https://api.deepseek.com" :readonly="busy || !profile.editable">
          </label>
          <label>默认模型
            <input v-model="model" type="text" list="provider-models" placeholder="手动输入或读取模型列表" :readonly="busy || !profile.editable">
            <datalist id="provider-models"><option v-for="item in models" :key="item" :value="item" /></datalist>
          </label>
          <label>API Key
            <input v-model="key" type="password" autocomplete="off" :disabled="busy || !profile.editable || removeKey"
              @input="discardedKey = false"
              :placeholder="profile.has_key && !endpointChanged ? '已配置，输入新密钥可替换' : '输入你的 API Key'">
          </label>
        </div>
        <p v-if="discardedKey" class="notice" role="status">服务商或 API 地址已变更，已清空未保存的模型密钥。请为当前地址重新填写。</p>
        <p v-if="profile.has_key && endpointChanged && !key.trim()" class="muted">保存时将移除旧地址的模型密钥。</p>
        <label v-if="profile.has_key && profile.editable && !endpointChanged" class="check-row"><input v-model="removeKey" :disabled="busy" type="checkbox">移除已保存的 API Key</label>
        <div class="control-actions checks">
          <button type="button" class="button secondary compact" :disabled="busy || changed || !profile.has_key" @click="check('models')">测试连接并读取模型</button>
          <button type="button" class="button secondary compact" :aria-describedby="profile.has_key && profile.model && !changed ? 'check-cost' : undefined" :disabled="busy || changed || !profile.has_key || !profile.model" @click="check('research')">验证模型输出</button>
          <span v-if="profile.has_key && profile.model && !changed" class="muted" id="check-cost">验证输出会请求模型一次，可能计费。</span>
          <span v-else-if="profile.editable && !profile.has_key" class="muted">保存密钥后可测试连接。</span>
        </div>
        <p v-if="results.models" :class="results.models.failed ? 'notice danger' : 'connection-result'" :role="results.models.failed ? 'alert' : 'status'">{{ results.models.message }}<template v-if="!results.models.failed && models.length"> · {{ models.length }} 个模型</template></p>
        <p v-if="results.research" :class="results.research.failed ? 'notice danger' : 'connection-result'" :role="results.research.failed ? 'alert' : 'status'">{{ results.research.message }}</p>
      </div>
    </section>
    <section class="card">
      <div class="card-header"><div class="card-icon"><LibraryBig :size="18" /></div><h2>资料范围</h2></div>
      <div class="form-content">
        <div class="import-row">
          <label class="check-row"><input v-model="arxiv" type="checkbox" :disabled="busy || !profile.editable">启用 arXiv</label>
          <button type="button" class="button secondary compact" :disabled="busy || !arxiv" @click="check('arxiv')">测试 arXiv</button>
        </div>
        <p v-if="results.arxiv" :class="results.arxiv.failed ? 'notice danger' : 'muted'" :role="results.arxiv.failed ? 'alert' : 'status'">{{ results.arxiv.message }}</p>
        <div class="import-row">
          <label class="check-row"><input v-model="openalex" type="checkbox" :disabled="busy || !profile.editable">启用 OpenAlex</label>
          <button type="button" class="button secondary compact" :disabled="!openalex || busy || changed" @click="check('openalex')">测试 OpenAlex</button>
        </div>
        <p v-if="!arxiv && !openalex" class="notice">请至少启用一个资料来源。</p>
        <template v-if="openalex">
          <label class="settings-key">OpenAlex API Key
            <input v-model="openalexKey" type="password" autocomplete="off" :disabled="busy || !profile.editable || removeOpenAlexKey"
              :placeholder="profile.has_openalex_key ? '已配置' : '可选，使用 OpenAlex 单独的密钥'">
          </label>
          <label v-if="profile.has_openalex_key && profile.editable" class="check-row"><input v-model="removeOpenAlexKey" :disabled="busy" type="checkbox">移除已保存的 OpenAlex 密钥</label>
          <p v-if="results.openalex" :class="results.openalex.failed ? 'notice danger' : 'muted'" :role="results.openalex.failed ? 'alert' : 'status'">{{ results.openalex.message }}</p>
        </template>
      </div>
    </section>
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
    <div class="control-actions save-settings">
      <p v-if="status" class="connection-result" role="status">{{ status }}</p>
      <button v-if="profile.editable" class="button primary" type="submit" :disabled="busy || !changed || (!arxiv && !openalex)">保存设置</button>
    </div>
  </form>
</template>

<style scoped>
.card-header { border: 0; padding-block: 17px 0; gap: 9px; }
.card-icon { flex-basis: 32px; height: 32px; border-radius: 9px; }
.form-content { padding-block: 15px 18px; gap: 12px; }
.settings-fields input, select, .settings-key input, .check-row { font-weight: 400; }
.checks { margin-top: 3px; }
.save-settings { justify-content: flex-end; gap: 12px; }
.save-settings button { padding-inline: 22px; }
@media (max-width: 480px) {
  .checks .button { flex: auto; padding-inline: 6px; font-size: 12px; }
  .save-settings button { width: 100%; min-height: 44px; }
}
</style>
