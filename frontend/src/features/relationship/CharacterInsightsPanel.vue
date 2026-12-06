<script setup lang="ts">
import type { CharacterBond, CharacterState } from "../../types";

defineProps<{
  characterState: CharacterState | null;
  characterBond: CharacterBond | null;
  energyPercent: number;
  resonancePercent: number;
}>();

const stateExpanded = defineModel<boolean>("stateExpanded", { required: true });
const bondExpanded = defineModel<boolean>("bondExpanded", { required: true });
</script>

<template>
  <section class="memory-section">
    <div class="section-title">
      <div>
        <p class="eyebrow">State</p>
        <h3>{{ characterState?.mood || "No state" }}</h3>
      </div>
      <button class="ghost muted" @click="stateExpanded = !stateExpanded">
        {{ stateExpanded ? "Hide" : "Detail" }}
      </button>
    </div>

    <section v-if="characterState" class="state-strip side-strip">
      <button class="state-summary" type="button" @click="stateExpanded = !stateExpanded">
        <span>
          <small>Tone</small>
          <strong>{{ characterState.tone }}</strong>
        </span>
        <span>
          <small>Distance</small>
          <strong>{{ characterState.distance }}</strong>
        </span>
        <span class="state-focus">
          <small>Focus</small>
          <strong>{{ characterState.focus }}</strong>
        </span>
      </button>
      <div class="state-bars">
        <label>
          <span>Energy {{ energyPercent }}%</span>
          <i><b :style="{ width: `${energyPercent}%` }"></b></i>
        </label>
        <label>
          <span>Live Resonance {{ resonancePercent }}%</span>
          <i><b :style="{ width: `${resonancePercent}%` }"></b></i>
        </label>
      </div>
      <dl v-if="stateExpanded" class="state-detail">
        <div>
          <dt>Pace</dt>
          <dd>{{ characterState.behavior.pace }}</dd>
        </div>
        <div>
          <dt>Initiative</dt>
          <dd>{{ characterState.behavior.initiative }}</dd>
        </div>
        <div>
          <dt>Warmth</dt>
          <dd>{{ characterState.behavior.warmth }}</dd>
        </div>
        <div>
          <dt>Memory Use</dt>
          <dd>{{ characterState.behavior.memory_use }}</dd>
        </div>
        <div>
          <dt>Avoid</dt>
          <dd>{{ characterState.behavior.avoid }}</dd>
        </div>
        <div>
          <dt>Evidence</dt>
          <dd>{{ characterState.last_shift || characterState.evidence }}</dd>
        </div>
      </dl>
    </section>
  </section>

  <section class="memory-section">
    <div class="section-title">
      <div>
        <p class="eyebrow">Bond</p>
        <h3>{{ characterBond ? `${characterBond.familiarity_stage} · ${characterBond.relationship_condition}` : "No bond" }}</h3>
      </div>
      <button class="ghost muted" @click="bondExpanded = !bondExpanded">
        {{ bondExpanded ? "Hide" : "Detail" }}
      </button>
    </div>

    <section v-if="characterBond" class="bond-strip side-strip">
      <button class="bond-summary" type="button" @click="bondExpanded = !bondExpanded">
        <span>
          <small>关系阶段</small>
          <strong>{{ characterBond.familiarity_stage }}</strong>
        </span>
        <span class="bond-preference">
          <small>Preference</small>
          <strong>{{ characterBond.interaction_preferences }}</strong>
        </span>
      </button>
      <dl v-if="bondExpanded" class="bond-detail">
        <div>
          <dt>成长规则</dt>
          <dd>共同经历、明确的信任和边界尊重逐步推动关系。重复确认的收益有限；普通偏好与情绪分享不自动加分。关系受损后先修复，阶段不会改变角色身份或边界。数值是互动记录指标，范围 0–100。</dd>
        </div>
        <div>
          <dt>Condition</dt>
          <dd>{{ characterBond.relationship_condition }}</dd>
        </div>
        <div>
          <dt>Dimensions</dt>
          <dd>
            信任 {{ Math.round(characterBond.trust_level * 100) }} /
            熟悉 {{ Math.round(characterBond.closeness_level * 100) }} /
            边界安心 {{ Math.round(characterBond.boundary_safety * 100) }}
          </dd>
        </div>
        <div>
          <dt>Trust</dt>
          <dd>{{ characterBond.trust_notes }}</dd>
        </div>
        <div>
          <dt>Boundary</dt>
          <dd>{{ characterBond.boundary_notes }}</dd>
        </div>
        <div>
          <dt>Milestones</dt>
          <dd>{{ characterBond.milestones.length ? characterBond.milestones.join(" / ") : "暂无关键节点" }}</dd>
        </div>
        <div>
          <dt>Evidence</dt>
          <dd>{{ characterBond.evidence }}</dd>
        </div>
      </dl>
    </section>
  </section>
</template>
