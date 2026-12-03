import { onScopeDispose, watch, type Ref } from 'vue';

// Reopening the same session must not reload over unsaved project/canvas edits.
export function useLegacyNovelSession(session: Ref<string>, active: Ref<boolean>, reset: () => void,
  load: () => Promise<boolean | void>) {
  let loaded = '', pending = '', generation = 0;
  watch(session, () => { generation++; loaded = ''; pending = ''; reset(); }, { flush: 'sync' });
  watch([session, active], async ([id, visible]) => {
    if (!visible || !id || loaded === id || pending === id) return;
    const view = generation;
    pending = id;
    try {
      const success = await load();
      if (view === generation && success !== false) loaded = id;
    } finally {
      if (view === generation) pending = '';
    }
  }, { immediate: true });
  onScopeDispose(() => { generation++; });
}
