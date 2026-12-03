<script setup lang="ts">
import { computed, toRef } from 'vue';
import { evidenceSpans, editEvidence, factReady } from './facts';
import { useFactEditor } from './useFactEditor';
import type { FactDraft } from './types';

const props = defineProps<{ facts: FactDraft[]; body: string; disabled: boolean; canSave: boolean }>();
const emit = defineEmits<{ 'update:facts': [facts: FactDraft[]]; save: []; cancel: [] }>();
const facts = computed({ get: () => props.facts, set: value => emit('update:facts', value) });
const editor = useFactEditor(facts, toRef(props, 'disabled'));
const { query, category, selected, visible, undoStack, notice, mergeDraft, mergeIndices, keepEvidence, proposed, canMerge } = editor;
const kinds: Record<string, string> = { event: '已发生事件', knowledge: '人物认知或打算', open_thread: '未解决线索' };
const invalid = computed(() => props.facts.filter(f => !factReady(f)).length);
const value = (event: Event) => (event.target as HTMLInputElement).value;
const checked = (event: Event) => (event.target as HTMLInputElement).checked;
</script>

<template>
  <fieldset :disabled="disabled" class="fact-editor">
    <legend>精简与核对事实</legend>
    <p class="muted">保留会影响后续情节的变化、人物认知和未解决线索。合并应描述同一件事，别把打算或承诺改成已经完成。</p>
    <details><summary>对照本章采用正文</summary><pre class="fact-source">{{ body }}</pre></details>
    <p role="status" v-if="notice">{{ notice }}</p>

    <section v-if="mergeDraft" aria-label="合并预览" class="fact-merge">
      <h4>合并预览 · {{ mergeIndices.length }} 条 → 1 条</h4>
      <p class="muted">原条目尚未替换。先写清合并后的事实，再核对每段证据是否支持整条表述。</p>
      <ul><li v-for="index in mergeIndices" :key="index"><strong>{{ kinds[facts[index].category] }} · {{ facts[index].subject || '未指定人物' }}</strong>：{{ facts[index].statement }}</li></ul>
      <div class="fact-fields">
        <label>合并后类别<select v-model="mergeDraft.category"><option value="" disabled>原条目类别不同，请选择</option><option value="event">已发生事件</option><option value="knowledge">人物认知或打算</option><option value="open_thread">未解决线索</option></select></label>
        <label>合并后人物<input v-model="mergeDraft.subject" maxlength="200" placeholder="人物认知或打算必须注明人物" /></label>
      </div>
      <label>合并后的事实<textarea v-model="mergeDraft.statement" rows="3" maxlength="2000" placeholder="用一句完整表述写清同一变化；不同的事可以取消合并、分别保留。" /></label>
      <p>已选 {{ proposed ? evidenceSpans(proposed).length : 0 }} 段证据，最多三段。相同位置的重复原文只列一次。</p>
      <p class="error" v-if="proposed && evidenceSpans(proposed).length > 3">证据超过三段，不会自动删减。请核对后取消冗余证据；若每段都必要，请取消合并，保留为多条事实。</p>
      <div v-for="(span, index) in evidenceSpans(mergeDraft)" :key="index" class="fact-quote">
        <label class="fact-check"><input type="checkbox" v-model="keepEvidence[index]" />保留合并证据 {{ index + 1 }}</label>
        <label>合并原文证据 {{ index + 1 }}<textarea :value="span.text" :disabled="!keepEvidence[index]" maxlength="2000" rows="3" @input="editEvidence(mergeDraft!, index, value($event))" /></label>
      </div>
      <p class="muted" v-if="!canMerge">请填写事实、选择类别，人物认知需注明人物，并保留一至三段完整原文。</p>
      <div class="fact-actions"><button :disabled="!canMerge" @click="editor.applyMerge">应用合并到本次核对</button><button class="ghost" @click="editor.cancelMerge">取消合并</button></div>
    </section>

    <fieldset :disabled="!!mergeDraft" class="fact-list-controls">
      <div class="fact-fields">
        <label>筛选人物或事实<input v-model="query" type="search" placeholder="输入人物或关键词" /></label>
        <label>筛选事实类别<select v-model="category"><option value="">全部类别</option><option value="event">已发生事件</option><option value="knowledge">人物认知或打算</option><option value="open_thread">未解决线索</option></select></label>
      </div>
      <p>本次保留 {{ facts.length }} 条 · 显示 {{ visible.length }} 条 · 已选 {{ selected.length }} 条</p>
      <div class="fact-actions">
        <button class="ghost" :disabled="!visible.length" @click="editor.selectVisible">选择当前显示</button>
        <button class="ghost" :disabled="!selected.length" @click="selected = []">清空选择</button>
        <button :disabled="selected.length < 2" @click="editor.startMerge">预览合并所选</button>
        <button class="ghost" :disabled="!selected.length" @click="editor.remove()">移除所选</button>
        <button class="ghost" :disabled="!undoStack.length" @click="editor.undo">撤销上一步</button>
      </div>
      <p class="muted">筛选只影响显示，确认时保存全部保留条目。筛选变化会清空选择。移除可撤销，最近十步编辑或整理可恢复。</p>
      <p v-if="!facts.length">本次没有保留事实。仍可依据完整采用正文继续写作，也可以新增遗漏事实。</p>
      <p v-else-if="!visible.length">没有匹配条目，其他事实仍在本次确认列表中。</p>
      <article v-for="{ fact, index } in visible" :key="index" class="fact-row">
        <label class="fact-check"><input type="checkbox" :checked="selected.includes(index)" :aria-label="`选择事实 ${index + 1}`" @change="editor.select(index, checked($event))" /><strong>{{ index + 1 }}. {{ kinds[fact.category] }} · {{ fact.subject || '未指定人物' }}</strong></label>
        <p>{{ fact.statement || '尚未填写事实' }}</p>
        <details :open="!factReady(fact)"><summary>编辑与证据（{{ evidenceSpans(fact).length }} 段）</summary>
          <div class="fact-fields">
            <label>类别<select :value="fact.category" @change="editor.update(index, f => f.category = value($event))"><option value="event">已发生事件</option><option value="knowledge">人物认知或打算</option><option value="open_thread">未解决线索</option></select></label>
            <label>人物<input :value="fact.subject" maxlength="200" @input="editor.update(index, f => f.subject = value($event), `subject:${index}`)" @blur="editor.endEdit" /></label>
          </div>
          <label>事实表述<textarea :value="fact.statement" rows="2" maxlength="2000" @input="editor.update(index, f => f.statement = value($event), `statement:${index}`)" @blur="editor.endEdit" /></label>
          <div v-for="(span, sourceIndex) in evidenceSpans(fact)" :key="sourceIndex" class="fact-quote">
            <label>正文原文证据 {{ sourceIndex + 1 }}<textarea :value="span.text" maxlength="2000" rows="3" @input="editor.quote(index, sourceIndex, value($event))" @blur="editor.endEdit" /></label>
            <button v-if="evidenceSpans(fact).length > 1" class="ghost" @click="editor.update(index, f => f.evidence = evidenceSpans(f).filter((_, i) => i !== sourceIndex))">移除此段证据</button>
          </div>
          <button class="ghost" :disabled="evidenceSpans(fact).length >= 3" @click="editor.update(index, f => f.evidence = [...evidenceSpans(f), { text: '' }])">添加原文证据</button>
          <button class="ghost" @click="editor.remove([index])">移除此条事实</button>
        </details>
      </article>
      <button class="ghost" :disabled="facts.length >= 100" @click="editor.add">新增遗漏事实</button>
    </fieldset>

    <p class="error" v-if="invalid">有 {{ invalid }} 条事实尚未填完整，请展开“编辑与证据”核对。</p>
    <div class="fact-actions"><button :disabled="!canSave || !!mergeDraft || invalid > 0" @click="emit('save')">确认并保存事实</button><button class="ghost" @click="emit('cancel')">取消事实编辑</button></div>
    <p class="muted">确认后才进入后续章节，并标记依赖旧事实的章节需要复核。原候选及历次确认保留；采用正文不变。</p>
  </fieldset>
</template>

<style scoped>
.fact-editor button{cursor:pointer;border:1px solid #d6bd79;border-radius:7px;padding:9px 12px;background:#d6bd79;color:#1c2118;font:inherit;font-size:13px}.fact-editor button.ghost{background:transparent;border-color:#ffffff30;color:#e7e4d8}.fact-editor button:disabled{opacity:.4;cursor:default}.fact-editor button:focus-visible,.fact-editor summary:focus-visible{outline:2px solid #ead797;outline-offset:3px}
.fact-editor,.fact-list-controls{border:0;padding:0;min-width:0}.fact-editor legend{font-weight:700;margin-bottom:.5rem}.fact-fields{display:grid;grid-template-columns:1fr 1fr;gap:1rem;margin:.8rem 0}.fact-actions{display:flex;gap:.5rem;flex-wrap:wrap;margin:.8rem 0}.fact-check{display:flex;align-items:center;gap:.65rem}.fact-check input[type=checkbox]{width:1.1rem;min-width:1.1rem;height:1.1rem;margin:0;accent-color:#edc969}.fact-row{padding:1rem 0;border-bottom:1px solid #ffffff20}.fact-row p{margin:.5rem 0;white-space:pre-wrap;overflow-wrap:anywhere}.fact-row summary{font-size:.9rem;color:#c1b78f;cursor:pointer}.fact-merge{border-left:3px solid #edc969;padding:1rem;background:#edc96908;margin:1rem 0}.fact-merge h4{margin:0}.fact-merge li{margin:.6rem 0;overflow-wrap:anywhere}.fact-quote{margin:.8rem 0}.fact-source{white-space:pre-wrap;max-height:24rem;overflow:auto;overflow-wrap:anywhere}textarea{width:100%;box-sizing:border-box}fieldset:disabled{opacity:.65}@media(max-width:760px){.fact-fields{grid-template-columns:1fr}.fact-actions button{max-width:100%}}
</style>
