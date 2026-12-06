<script setup lang="ts">
import type { ContextSlot, MemoryItem, MemoryPane, MemoryPatch, MemoryHistoryEntry } from "../../types";

type MemoryFilter = "all" | "global" | "character" | "session" | "recall" | "history";
type MemoryCounts = Record<MemoryFilter, number>;
type PostprocessStage = { key: string; status: string; detail: string };

defineProps<{
  busy: boolean;
  saving: boolean;
  memoryPane: MemoryPane | null;
  memoryCounts: MemoryCounts;
  filteredMemories: MemoryItem[];
  memoryDiagnostics: Record<string, unknown>;
  postprocessStatus: string;
  postprocessStatusLabel: string;
  postprocessDetail: string;
  postprocessStages: PostprocessStage[];
  includedSlots: ContextSlot[];
  excludedSlots: ContextSlot[];
  memoryHistory: MemoryHistoryEntry[];
  memoryHistoryLoading: boolean;
  memoryHistoryError: string;
}>();

const statusLabels = { active: '有效', retracted: '已撤销', completed: '已完成', expired: '已过期' };

const manualNoteDraft = defineModel<string>("manualNoteDraft", { required: true });
const memoryFilter = defineModel<MemoryFilter>("memoryFilter", { required: true });
const memoryDraft = defineModel<MemoryPatch>("memoryDraft", { required: true });
const editingMemoryId = defineModel<string>("editingMemoryId", { required: true });
const expandedMemoryId = defineModel<string>("expandedMemoryId", { required: true });
const expandedSlotKey = defineModel<string>("expandedSlotKey", { required: true });

defineEmits<{
  toggleFreeze: [];
  saveMemoryNote: [];
  saveMemoryItem: [memoryId: string];
  cancelEditMemory: [];
  startEditMemory: [memory: MemoryItem];
  removeMemoryItem: [memoryId: string];
  toggleMemoryDetails: [memoryId: string];
  toggleSlotDetails: [slotKey: string];
}>();
</script>

<template>
  <section class="memory-section">
    <div class="section-title">
      <div>
        <p class="eyebrow">Memory</p>
        <h3>{{ memoryPane?.frozen ? "Frozen" : "Live" }}</h3>
      </div>
      <button class="ghost" :disabled="busy" @click="$emit('toggleFreeze')">
        {{ memoryPane?.frozen ? "Unfreeze" : "Freeze" }}
      </button>
    </div>

    <textarea v-model="manualNoteDraft" class="note" rows="4" placeholder="手动记忆" />
    <button class="wide" :disabled="busy" @click="$emit('saveMemoryNote')">Save note</button>
    <p v-if="saving" role="status">正在保存记忆，可继续编辑。</p>

    <div class="postprocess-diagnostics" :class="postprocessStatus">
      <div>
        <span>Analysis</span>
        <strong>{{ postprocessStatusLabel }}</strong>
      </div>
      <p>{{ postprocessDetail }}</p>
      <ul v-if="postprocessStages.length" class="postprocess-stages">
        <li v-for="stage in postprocessStages" :key="stage.key" :class="stage.status">
          <span>{{ stage.key }}</span>
          <strong>{{ stage.status }}</strong>
          <small v-if="stage.detail">{{ stage.detail }}</small>
        </li>
      </ul>
      <small v-if="memoryDiagnostics.finished_at">{{ memoryDiagnostics.finished_at }}</small>
    </div>

    <div class="memory-tabs">
      <button :class="{ active: memoryFilter === 'all' }" @click="memoryFilter = 'all'">有效 {{ memoryCounts.all }}</button>
      <button :class="{ active: memoryFilter === 'global' }" @click="memoryFilter = 'global'">Global {{ memoryCounts.global }}</button>
      <button :class="{ active: memoryFilter === 'character' }" @click="memoryFilter = 'character'">Role {{ memoryCounts.character }}</button>
      <button :class="{ active: memoryFilter === 'session' }" @click="memoryFilter = 'session'">Session {{ memoryCounts.session }}</button>
      <button :class="{ active: memoryFilter === 'recall' }" @click="memoryFilter = 'recall'">Recall {{ memoryCounts.recall }}</button>
      <button :class="{ active: memoryFilter === 'history' }" @click="memoryFilter = 'history'">已归档 {{ memoryCounts.history }}</button>
    </div>

    <div class="memory-list">
      <div v-for="memory in filteredMemories" :key="memory.id" class="memory-item">
        <template v-if="editingMemoryId === memory.id">
          <div class="memory-edit-grid">
            <label>
              <span>状态</span>
              <select v-model="memoryDraft.status">
                <option value="active">有效（归档记录将恢复使用）</option>
                <option value="retracted">已撤销</option>
                <option value="completed" :disabled="!['open_thread', 'relationship_progress'].includes(memoryDraft.memory_type || '')">已完成（待办 / 旧约定）</option>
                <option value="expired">已过期</option>
              </select>
            </label>
            <label>
              <span>Scope</span>
              <select v-model="memoryDraft.memory_scope">
                <option value="global">global</option>
                <option value="character">character</option>
                <option value="session">session</option>
              </select>
            </label>
            <label>
              <span>Type</span>
              <select v-model="memoryDraft.memory_type">
                <option value="stable_user_info">stable_user_info</option>
                <option value="user_preference">user_preference</option>
                <option value="relationship_progress">relationship_progress</option>
                <option value="open_thread">open_thread</option>
                <option value="recent_emotion">recent_emotion</option>
              </select>
            </label>
          </div>
          <textarea v-model="memoryDraft.content" class="note compact" rows="3" />
          <label class="range-field">
            <span>Importance {{ Math.round(Number(memoryDraft.importance || 0) * 100) }}%</span>
            <input v-model.number="memoryDraft.importance" type="range" min="0" max="1" step="0.05" />
          </label>
          <div class="memory-actions">
            <button class="ghost" :disabled="busy" @click="$emit('saveMemoryItem', memory.id)">Save</button>
            <button class="ghost muted" @click="$emit('cancelEditMemory')">Cancel</button>
          </div>
        </template>
        <template v-else>
          <div class="memory-meta">
            <button class="memory-title" @click="$emit('toggleMemoryDetails', memory.id)">
              {{ memory.memory_scope }} / {{ memory.memory_type }}
            </button>
            <div class="memory-actions">
              <button @click="$emit('startEditMemory', memory)">Edit</button>
              <button :disabled="busy" @click="$emit('removeMemoryItem', memory.id)">Delete</button>
            </div>
          </div>
          <div class="score-row">
            <span>importance {{ Math.round(memory.importance * 100) }}%</span>
            <span>confidence {{ Math.round(memory.confidence * 100) }}%</span>
          </div>
          <p>{{ memory.content }}</p>
          <small v-if="memory.task_participants?.length">共享任务 · {{ memory.task_participants.map(item => item.name).join('、') }} · 完成、取消与编辑会同步到参与角色</small>
          <small>{{ statusLabels[memory.status || 'active'] }}<template v-if="memory.subject === 'roleplay'"> · 扮演身份</template><template v-if="memory.expires_at"> · 有效至 {{ memory.expires_at }} UTC</template></small>
          <dl v-if="expandedMemoryId === memory.id" class="detail-grid">
            <div>
              <dt>ID</dt>
              <dd>{{ memory.id }}</dd>
            </div>
            <div>
              <dt>Source</dt>
              <dd>{{ memory.source_message_id || "manual / unknown" }}</dd>
            </div>
            <div>
              <dt>Created</dt>
              <dd>{{ memory.created_at }}</dd>
            </div>
            <div>
              <dt>Updated</dt>
              <dd>{{ memory.updated_at }}</dd>
            </div>
          </dl>
          <div v-if="expandedMemoryId === memory.id">
            <p v-if="memory.evidence_text">依据：{{ memory.evidence_text }}</p>
            <p v-if="memoryHistoryLoading" role="status">正在加载修改记录…</p>
            <p v-if="memoryHistoryError" role="alert">{{ memoryHistoryError }}</p>
            <details v-if="memoryHistory.length">
              <summary>修改记录（{{ memoryHistory.length }}）</summary>
              <p v-for="entry in memoryHistory" :key="`${entry.snapshot.revision}-${entry.changed_at}`">
                {{ entry.changed_at }} · 修改前：{{ entry.snapshot.content }}（{{ statusLabels[entry.snapshot.status || 'active'] }}）
              </p>
            </details>
          </div>
        </template>
      </div>
      <div v-if="!filteredMemories.length" class="empty">No memory in this view.</div>
    </div>
  </section>

  <section class="memory-section">
    <div class="section-title">
      <div>
        <p class="eyebrow">Prompt Stack</p>
        <h3>{{ includedSlots.length }} included</h3>
      </div>
    </div>

    <div class="slot-list">
      <div v-for="slot in includedSlots" :key="slot.key" class="slot-item" :class="{ expanded: expandedSlotKey === slot.key }">
        <div @click="$emit('toggleSlotDetails', slot.key)">
          <strong>{{ slot.key }}</strong>
          <span>{{ slot.priority }} / {{ slot.token_budget }}</span>
        </div>
        <p>{{ slot.content }}</p>
        <dl v-if="expandedSlotKey === slot.key" class="detail-grid">
          <div>
            <dt>Role</dt>
            <dd>{{ slot.role }}</dd>
          </div>
          <div>
            <dt>Included</dt>
            <dd>{{ slot.included ? "yes" : "no" }}</dd>
          </div>
          <div>
            <dt>Budget</dt>
            <dd>{{ slot.token_budget }}</dd>
          </div>
        </dl>
      </div>
      <div v-if="excludedSlots.length" class="excluded">{{ excludedSlots.length }} excluded by budget</div>
    </div>
  </section>
</template>
