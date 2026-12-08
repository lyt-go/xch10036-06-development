<template>
  <section class="page comp-page" data-testid="compensation-workbench">
    <header class="page-head">
      <div>
        <h2>位移补偿复核工作台</h2>
        <p class="page-desc">
          复核员选择同一测点与同一观测时间窗口，用同点空气温度核对位移变化量；
          跨桥温度、窗口以外记录一律排除。同一时段允许补录一笔有来源、附原温标的温度更正，
          复核结论关联评估报告审核入口，重复提交只算一次，前轮位移与后轮温度不混算。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="load-materials" type="button" :disabled="busy === 'materials'" @click="loadMaterials(true)">
          {{ busy === 'materials' ? '核对中…' : '核对所选窗口材料' }}
        </button>
        <button class="btn" type="button" @click="refreshAll">刷新全部</button>
      </div>
    </header>

    <div v-if="banner" class="banner" :class="banner.kind" data-testid="comp-banner">{{ banner.text }}</div>

    <!-- 范围选择 -->
    <form class="filter-bar scope-bar" @submit.prevent="loadMaterials(true)">
      <label class="filter-item">
        <span>测点编号（同测点）</span>
        <select v-model="form.pointCode" data-testid="point-select" @change="onPointChange">
          <option v-for="p in points" :key="p.point_code" :value="p.point_code">
            {{ p.point_code }}（{{ p.bridge_name }}）
          </option>
        </select>
      </label>
      <label class="filter-item">
        <span>观测窗口开始</span>
        <input v-model="form.windowStart" data-testid="window-start" placeholder="2026-09-04 08:00" />
      </label>
      <label class="filter-item">
        <span>观测窗口结束</span>
        <input v-model="form.windowEnd" data-testid="window-end" placeholder="2026-09-04 18:00" />
      </label>
      <label class="filter-item">
        <span>所属桥梁（范围校验）</span>
        <input v-model="form.bridgeName" data-testid="bridge-name" />
      </label>
      <button class="btn primary" type="submit">加载材料</button>
    </form>

    <!-- 材料核对结果 -->
    <template v-if="materials">
      <div class="material-grid">
        <article class="panel">
          <h3>窗口内可用位移记录（{{ materials.displacement_records.length }}）</h3>
          <div class="table-scroll">
            <table class="data-table">
              <thead><tr><th>记录编号</th><th>采集时间</th><th>水平位移</th><th>解析值</th></tr></thead>
              <tbody>
                <tr v-for="d in materials.displacement_records" :key="`d-${d.id}`">
                  <td>{{ d.记录编号 }}</td><td>{{ d.采集时间 }}</td><td>{{ d.水平位移 }}</td>
                  <td>{{ d.水平位移mm }}mm</td>
                </tr>
                <tr v-if="!materials.displacement_records.length"><td colspan="4" class="empty-state">窗口内无位移记录</td></tr>
              </tbody>
            </table>
          </div>
        </article>

        <article class="panel">
          <h3>窗口内可用同点温度记录（{{ materials.temperature_records.length }}）</h3>
          <div class="table-scroll">
            <table class="data-table">
              <thead><tr><th>记录编号</th><th>时间</th><th>温度</th><th>来源 / 原温标</th></tr></thead>
              <tbody>
                <tr v-for="t in materials.temperature_records" :key="`t-${t.id}`">
                  <td>{{ t.记录编号 }}</td><td>{{ t.记录时间 }}</td>
                  <td><strong>{{ t['温度值℃'] }}℃</strong>（{{ t.温标 || '℃' }}）</td>
                  <td class="source-cell">{{ t.数据来源 }}<span v-if="t.原温标" class="scale-note">原温标：{{ t.原温标 }}</span></td>
                </tr>
                <tr v-if="!materials.temperature_records.length"><td colspan="4" class="empty-state">窗口内无可用温度记录</td></tr>
              </tbody>
            </table>
          </div>
        </article>
      </div>

      <article class="panel excluded-panel" data-testid="excluded-materials">
        <h3>范围核对排除记录（{{ materials.temperature_excluded.length + materials.displacement_excluded.length }}）
          <span class="panel-hint">跨桥 / 测点不符 / 窗口外均不得用于计算</span>
        </h3>
        <div class="table-scroll">
          <table class="data-table">
            <thead><tr><th>记录</th><th>类型</th><th>时间/桥梁</th><th>排除原因</th></tr></thead>
            <tbody>
              <tr v-for="(t, i) in excludedRows" :key="`x-${i}`" class="excluded-row">
                <td>{{ t.记录编号 }}</td>
                <td>{{ t.module === 'temperature_monitor' ? '温度' : '位移' }}</td>
                <td>{{ t.记录时间 || t.采集时间 }}<br />{{ t.对应桥梁 || t.传感器编号 }}</td>
                <td>
                  <span v-for="r in t.screen?.reasons || []" :key="r.code" class="reason-badge" :data-code="r.code">
                    {{ reasonLabel(r.code) }}
                  </span>
                  <div class="reason-detail" v-for="r in t.screen?.reasons || []" :key="`d-${r.code}`">{{ r.detail }}</div>
                </td>
              </tr>
              <tr v-if="!excludedRows.length"><td colspan="4" class="empty-state">没有被排除的候选记录</td></tr>
            </tbody>
          </table>
        </div>
      </article>

      <!-- 复核与更正操作 -->
      <div class="action-grid">
        <article class="panel form-panel">
          <h3>发起位移补偿复核</h3>
          <label class="field">
            <span>温度依据记录（必须同点同窗）</span>
            <select v-model="reviewTempId" data-testid="review-temp-select">
              <option value="" disabled>请选择温度记录</option>
              <option v-for="t in materials.temperature_records" :key="`rt-${t.id}`" :value="t.id">
                {{ t.记录编号 }} · {{ t['温度值℃'] }}℃ · {{ t.数据来源 }}
              </option>
            </select>
          </label>
          <div class="field-row">
            <label class="field">
              <span>复核员</span>
              <input v-model="reviewForm.reviewer" data-testid="reviewer" />
            </label>
            <label class="field">
              <span>幂等键（可空，重复提交同键只算一次）</span>
              <input v-model="reviewForm.idempotencyKey" placeholder="例如 W3-R1-21" data-testid="review-idem" />
            </label>
          </div>
          <label class="check-field">
            <input type="checkbox" v-model="reviewForm.autoComplete" data-testid="auto-complete" />
            <span>创建后立即完成并正式受理（取消则生成「复核中」在途请求，可稍后完成）</span>
          </label>
          <div class="button-row">
            <button class="btn primary" data-testid="create-review" type="button" :disabled="busy === 'review' || !reviewTempId" @click="submitReview(true)">
              创建完整复核
            </button>
            <button class="btn" data-testid="create-inflight-review" type="button" :disabled="busy === 'review' || !reviewTempId" @click="submitReview(false)">
              创建在途复核
            </button>
          </div>
        </article>

        <article class="panel form-panel">
          <h3>补录一笔有来源温度更正</h3>
          <label class="field">
            <span>被更正的目标温度记录</span>
            <select v-model="correctionTargetId" data-testid="correction-target">
              <option value="" disabled>请选择原温度记录</option>
              <option v-for="t in materials.temperature_records" :key="`ct-${t.id}`" :value="t.id">
                {{ t.记录编号 }} · {{ t['温度值℃'] }}℃
              </option>
            </select>
          </label>
          <div class="field-row">
            <label class="field">
              <span>更正后温度（℃）</span>
              <input v-model.number="correctionForm.correctedTemperatureC" data-testid="corrected-temp" type="number" step="0.1" />
            </label>
            <label class="field">
              <span>温标</span>
              <input v-model="correctionForm.scale" data-testid="correction-scale" />
            </label>
          </div>
          <label class="field">
            <span>更正来源记录（第二来源，用于范围与谱系核对）</span>
            <select v-model="correctionSourceId" data-testid="correction-source-record">
              <option :value="null">不引用来源记录（手工登记）</option>
              <option v-for="t in materials.temperature_records" :key="`cs-${t.id}`" :value="t.id">
                {{ t.记录编号 }} · {{ t['温度值℃'] }}℃ · {{ t.数据来源 }}
              </option>
            </select>
          </label>
          <label class="field">
            <span>原温标 / 来源凭证</span>
            <input v-model="correctionForm.originalScale" data-testid="correction-scale-note" />
          </label>
          <label class="field">
            <span>更正来源（机构/仪器）与凭证</span>
            <input v-model="correctionForm.source" data-testid="correction-source" />
          </label>
          <label class="field">
            <span>来源凭证编号 / 复核单</span>
            <input v-model="correctionForm.sourceDoc" data-testid="correction-doc" />
          </label>
          <button class="btn primary" data-testid="submit-correction" type="button" :disabled="busy === 'correction' || !correctionTargetId" @click="submitCorrection">
            提交温度更正（重复提交幂等）
          </button>
        </article>
      </div>
    </template>

    <!-- 复核结果列表 -->
    <article class="panel">
      <h3>位移补偿复核结果（{{ reviews.length }}）</h3>
      <div class="table-scroll">
        <table class="data-table review-table">
          <thead>
            <tr>
              <th>复核编号</th><th>轮次</th><th>测点/桥梁</th><th>观测窗口</th><th>温度依据</th>
              <th>补偿后变化</th><th>判定</th><th>状态</th><th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in reviews" :key="r.id" :data-testid="`review-row-${r.id}`" :data-status="r.status">
              <td class="mono">{{ r.复核编号 }}</td>
              <td>R{{ r.复核轮次 }}</td>
              <td>{{ r.测点编号 }}<br /><span class="muted">{{ r.所属桥梁 }}</span></td>
              <td class="wrap-cell">{{ r.观测窗口 }}</td>
              <td class="wrap-cell">{{ r.温度依据摘要 }}</td>
              <td><strong>{{ r.补偿后变化量 }}</strong></td>
              <td>
                <span class="verdict" :data-code="r.计算结果?.verdict_code || 'pending'">
                  {{ r.计算结果?.verdict || '—' }}
                </span>
              </td>
              <td><span class="status-pill" :data-status="r.status">{{ r.status }}</span></td>
              <td class="row-actions">
                <button v-if="r.status === '复核中'" class="link" :data-testid="`complete-review-${r.id}`" type="button" @click="completeOne(r.id)">完成复核</button>
                <button class="link" :data-testid="`check-elig-${r.id}`" type="button" @click="checkEligibility(r.id)">资格核对</button>
                <button v-if="r.status === '已受理'" class="link" :data-testid="`new-round-${r.id}`" type="button" @click="newRound(r.id)">更正后新一轮</button>
                <button v-if="r.status === '已受理'" class="link" :data-testid="`report-from-review-${r.id}`" type="button" @click="createReportFromReview(r)">生成评估报告</button>
              </td>
            </tr>
            <tr v-if="!reviews.length"><td colspan="9" class="empty-state">暂无复核结果，请先加载材料并发起复核</td></tr>
          </tbody>
        </table>
      </div>
      <div v-for="(elig, id) in eligMap" :key="`elig-${id}`" class="elig-box">
        <h4>资格核对 · {{ elig.review_no }}</h4>
        <p>
          结论：
          <span class="badge" :class="elig.publishable ? 'badge-ok' : 'badge-bad'">
            {{ elig.publishable ? '可发布（最新合法完整结果）' : `不可发布（${elig.state}）` }}
          </span>
          <span v-if="elig.latest_legal_review" class="muted">
            最新合法复核：{{ elig.latest_legal_review.复核编号 }}
          </span>
        </p>
        <ul><li v-for="(reason, i) in elig.reasons" :key="i">{{ reason }}</li></ul>
      </div>
    </article>

    <!-- 报告待审清单 -->
    <article class="panel">
      <h3>评估报告审核入口 · 待审清单（{{ queue.length }}）</h3>
      <p class="panel-hint">复核结论落到待审清单后，审核者可在此查到已选材料是否还可发布；后续待审项始终解析到最新合法复核。</p>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr><th>报告编号</th><th>桥梁</th><th>类型</th><th>状态</th><th>关联复核</th><th>材料资格</th><th>最新合法复核</th><th>核对</th></tr>
          </thead>
          <tbody>
            <tr v-for="q in queue" :key="q.report_id" :data-testid="`queue-row-${q.report_id}`">
              <td class="mono">{{ q.报告编号 }}</td>
              <td>{{ q.对应桥梁 }}</td>
              <td class="wrap-cell">{{ q.报告类型 }}</td>
              <td><span class="status-pill" :data-status="q.状态">{{ q.状态 }}</span></td>
              <td class="mono">{{ q.补偿复核编号 || '—' }}</td>
              <td>
                <span class="badge" :class="q.publishable === true ? 'badge-ok' : q.publishable === false ? 'badge-bad' : 'badge-warn'">
                  {{ q.publishable === true ? '可发布' : q.publishable === false ? '不可发布' : '未关联复核' }}
                  （{{ stateLabel(q.material_state) }}）
                </span>
                <div v-for="(reason, i) in checkDetails[q.report_id]?.reasons || q.reasons" :key="i" class="reason-detail">{{ reason }}</div>
              </td>
              <td class="mono">{{ q.latest_legal_review_no || '—' }}</td>
              <td><button class="link" :data-testid="`queue-check-${q.report_id}`" type="button" @click="checkQueue(q.report_id)">材料核对</button></td>
            </tr>
            <tr v-if="!queue.length"><td colspan="8" class="empty-state">当前没有待审核报告</td></tr>
          </tbody>
        </table>
      </div>
    </article>

    <!-- 关联报告审核操作 -->
    <article class="panel">
      <h3>关联评估报告 · 提交 / 签发 / 签发资格</h3>
      <div class="report-create-row">
        <input v-model="reportNoInput" class="report-no-input" placeholder="新报告编号（可空，自动生成）" data-testid="new-report-no" />
        <span class="muted">在上方复核行点击「生成评估报告」即按该编号创建并自动提交审核。</span>
      </div>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr><th>报告编号</th><th>桥梁</th><th>等级</th><th>状态</th><th>补偿复核</th><th>签发资格 / 待补责任</th><th>审核操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="rp in linkedReports" :key="rp.id" :data-testid="`linked-report-${rp.id}`">
              <td class="mono">{{ rp.报告编号 }}</td>
              <td>{{ rp.对应桥梁 }}</td>
              <td class="wrap-cell">{{ rp.评估等级 }}</td>
              <td><span class="status-pill" :data-status="rp.status">{{ rp.status }}</span></td>
              <td class="mono">{{ rp.补偿复核编号 }}</td>
              <td class="wrap-cell">
                <template v-if="rp['签发资格评估']">
                  <span class="badge" :class="rp['签发资格评估'].qualification_code === 'complete_qualification' ? 'badge-ok' : 'badge-bad'">
                    {{ qualificationLabel(rp['签发资格评估'].qualification_code) }}
                  </span>
                  <div v-if="rp['签发资格评估'].duty" class="reason-detail">
                    待补责任：{{ rp['签发资格评估'].duty.status }}
                    <template v-if="rp['签发资格评估'].duty.closed_by_report_no">
                      （由 {{ rp['签发资格评估'].duty.closed_by_report_no }} 承接）
                    </template>
                  </div>
                </template>
                <span v-else class="muted">尚未记录签发评估</span>
              </td>
              <td class="row-actions">
                <button v-if="rp.status === '编制中'" class="link" :data-testid="`submit-report-${rp.id}`" type="button" @click="submitLinkedReport(rp)">提交审核</button>
                <button v-if="rp.status === '待审核'" class="link" :data-testid="`publish-report-${rp.id}`" type="button" @click="publishLinkedReport(rp)">确认签发</button>
                <button v-if="rp.status === '已发布'" class="link" :data-testid="`view-assessment-${rp.id}`" type="button" @click="viewAssessment(rp)">查看签发评估</button>
              </td>
            </tr>
            <tr v-if="!linkedReports.length"><td colspan="7" class="empty-state">还没有关联补偿复核的评估报告</td></tr>
          </tbody>
        </table>
      </div>
      <div v-if="assessmentDetail" class="assessment-box" data-testid="assessment-detail">
        <h4>签发资格评估 · {{ assessmentDetail.report_no }}（{{ assessmentDetail.actor }} @ {{ assessmentDetail.at }}）</h4>
        <p><span class="badge" :class="assessmentDetail.qualification_code === 'complete_qualification' ? 'badge-ok' : 'badge-bad'">
          {{ qualificationLabel(assessmentDetail.qualification_code) }}</span></p>
        <p class="wrap-cell">{{ assessmentDetail.qualification_text }}</p>
        <div v-if="assessmentDetail.duty" class="duty-box">
          <strong>待补责任（{{ assessmentDetail.duty.status }}）：</strong>{{ assessmentDetail.duty.responsibility }}
          <span v-if="assessmentDetail.duty.owner">责任归属：{{ assessmentDetail.duty.owner }}</span>
        </div>
      </div>
    </article>

    <!-- 签发比较 -->
    <article class="panel">
      <h3>第一次实际签发 vs 更正后新报告 · 资格与待补责任比较</h3>
      <div class="compare-bar">
        <label class="field inline">
          <span>第一次报告（21℃ 复核）</span>
          <select v-model.number="compareFirstId" data-testid="compare-first">
            <option :value="''">选择报告</option>
            <option v-for="rp in linkedReports" :key="`cf-${rp.id}`" :value="rp.id">{{ rp.报告编号 }}（{{ rp.补偿复核编号 }}）</option>
          </select>
        </label>
        <span class="compare-arrow">→</span>
        <label class="field inline">
          <span>更正后新报告（18℃ 复核）</span>
          <select v-model.number="compareSecondId" data-testid="compare-second">
            <option :value="''">选择报告</option>
            <option v-for="rp in linkedReports" :key="`cs-${rp.id}`" :value="rp.id">{{ rp.报告编号 }}（{{ rp.补偿复核编号 }}）</option>
          </select>
        </label>
        <button class="btn primary" data-testid="run-compare" type="button" :disabled="busy === 'compare' || !compareFirstId || !compareSecondId" @click="runCompare">生成比较</button>
      </div>
      <div v-if="comparison" data-testid="comparison-result">
        <div v-if="comparison.delta" class="delta-row">
          <span class="delta-chip">温度差 {{ comparison.delta.temperature_delta_c }}℃</span>
          <span class="delta-chip">补偿后变化差 +{{ comparison.delta.compensated_change_delta_mm }}mm</span>
          <span class="delta-chip" :class="{ changed: comparison.delta.verdict_changed }">
            判定变化：{{ comparison.first_issuance.verdict }} → {{ comparison.corrected_issuance.verdict }}
          </span>
        </div>
        <div class="compare-grid">
          <div class="compare-card first">
            <h4>第一次实际签发 · {{ comparison.first_issuance.report_no }}</h4>
            <p>状态：{{ comparison.first_issuance.status }}｜等级：{{ comparison.first_issuance.grade }}</p>
            <p>依据复核：{{ comparison.first_issuance.linked_review_no }}</p>
            <p>温度口径：{{ comparison.first_issuance.temperature_c }}℃（{{ comparison.first_issuance.temperature_basis }}）</p>
            <p>补偿后变化：{{ comparison.first_issuance.compensated_change_mm }}mm（{{ comparison.first_issuance.verdict }}）</p>
            <p><span class="badge badge-bad">{{ qualificationLabel(comparison.first_issuance.issuance_qualification_code) }}</span></p>
            <p class="wrap-cell">{{ comparison.first_issuance.issuance_qualification_text }}</p>
            <div v-if="comparison.first_issuance.supplement_duty" class="duty-box">
              待补责任：{{ comparison.first_issuance.supplement_duty.status }}
              <span v-if="comparison.first_issuance.supplement_duty.closed_by_report_no">
                ／已由 {{ comparison.first_issuance.supplement_duty.closed_by_report_no }} 承接
              </span>
            </div>
          </div>
          <div class="compare-card corrected">
            <h4>更正后新报告 · {{ comparison.corrected_issuance.report_no }}</h4>
            <p>状态：{{ comparison.corrected_issuance.status }}｜等级：{{ comparison.corrected_issuance.grade }}</p>
            <p>依据复核：{{ comparison.corrected_issuance.linked_review_no }}（更正 {{ comparison.corrected_issuance.correction_no }}）</p>
            <p>温度口径：{{ comparison.corrected_issuance.temperature_c }}℃（{{ comparison.corrected_issuance.temperature_basis }}；原温标：{{ comparison.corrected_issuance.original_scale }}）</p>
            <p>补偿后变化：{{ comparison.corrected_issuance.compensated_change_mm }}mm（{{ comparison.corrected_issuance.verdict }}）</p>
            <p><span class="badge badge-ok">{{ qualificationLabel(comparison.corrected_issuance.issuance_qualification_code) }}</span></p>
            <p class="wrap-cell">{{ comparison.corrected_issuance.issuance_qualification_text }}</p>
          </div>
        </div>
        <p class="compare-conclusion">{{ comparison.conclusion }}</p>
        <p class="scope-guarantee">范围保证：{{ comparison.scope_guarantee }}</p>
      </div>
    </article>

    <footer class="page-foot">
      <span>位移补偿复核链路：W-3 同点两份不同来源温度记录（21℃ 自动站 / 18℃ 人工标准温度计附原温标）</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import { listEntries, runAction as runReportAction } from '@/api/backend-service'
import {
  compareIssuances,
  completeReview,
  createCorrectedRound,
  createReportForReview,
  createReview,
  fetchMaterials,
  fetchPoints,
  fetchReportQueue,
  fetchReviews,
  materialCheck,
  recordIssuance,
  reviewPublishability,
  submitCorrection as submitCorrectionApi,
  type MaterialBrief,
  type Materials,
  type QueueItem,
} from '@/api/compensation'

const points = ref<Array<Record<string, any>>>([])
const materials = ref<Materials | null>(null)
const reviews = ref<Record<string, any>[]>([])
const queue = ref<QueueItem[]>([])
const linkedReports = ref<Record<string, any>[]>([])
const checkDetails = ref<Record<number, any>>({})
const eligMap = ref<Record<number, any>>({})
const assessmentDetail = ref<Record<string, any> | null>(null)
const comparison = ref<Record<string, any> | null>(null)
const compareFirstId = ref<number | ''>('')
const compareSecondId = ref<number | ''>('')
const busy = ref<string>('')
const banner = ref<{ kind: 'ok' | 'err'; text: string } | null>(null)
const errorMessage = ref('')

const form = reactive({
  pointCode: 'W-3',
  windowStart: '2026-09-04 08:00',
  windowEnd: '2026-09-04 18:00',
  bridgeName: '珠江跨海大桥',
})

const reviewTempId = ref<number | ''>('')
const reviewForm = reactive({ reviewer: '复核员·林岚', idempotencyKey: '', autoComplete: true })

const correctionTargetId = ref<number | ''>('')
const correctionSourceId = ref<number | null>(null)
const correctionForm = reactive({
  correctedTemperatureC: 18,
  scale: '℃',
  originalScale: '摄氏温标（℃，分度值 0.2℃）',
  source: '人工复核：标准玻璃液体温度计',
  sourceDoc: '检定证书 CAL-2026-0881；现场复核单 HF-W3-20260904',
  submittedBy: '刘技师',
})
const reportNoInput = ref('')

const excludedRows = computed<MaterialBrief[]>(() => {
  if (!materials.value) return []
  return [...materials.value.temperature_excluded, ...materials.value.displacement_excluded]
})

function showBanner(kind: 'ok' | 'err', text: string) {
  banner.value = { kind, text }
  if (kind === 'err') errorMessage.value = text
  else errorMessage.value = ''
}

function reasonLabel(code: string): string {
  return {
    cross_bridge: '跨桥记录·排除',
    point_mismatch: '测点不符·排除',
    out_of_window: '窗口外·排除',
    unparseable_temperature: '温度无法解析',
    unparseable_displacement: '位移无法解析',
  }[code] || code
}

function stateLabel(state: string): string {
  return {
    latest_complete: '最新完整',
    basis_conflicted: '更正冲突',
    superseded: '已被替代',
    review_incomplete: '复核未完成',
    no_comp_review: '未关联复核',
  }[state] || state
}

function qualificationLabel(code: string): string {
  return {
    complete_qualification: '签发资格完整（最新合法复核）',
    issued_with_conflict_duty: '时点有效但带待补责任',
    issued_superseded_duty: '签发后被替代·待补正',
    issued_without_complete_review: '缺完整复核·资格不完整',
  }[code] || code
}

async function withBusy(key: string, fn: () => Promise<void>) {
  busy.value = key
  banner.value = null
  try {
    await fn()
  } catch (e) {
    const msg = e instanceof Error ? e.message : '操作失败'
    showBanner('err', msg)
    errorMessage.value = msg
  } finally {
    busy.value = ''
  }
}

async function loadPoints() {
  const res = await fetchPoints()
  points.value = res.points
  const current = res.points.find((p) => p.point_code === form.pointCode)
  if (current) form.bridgeName = current.bridge_name
}

function onPointChange() {
  const p = points.value.find((x) => x.point_code === form.pointCode)
  if (p) form.bridgeName = p.bridge_name
}

async function loadMaterials(announce = false) {
  await withBusy('materials', async () => {
    const res = await fetchMaterials(form.pointCode, form.windowStart, form.windowEnd, form.bridgeName)
    materials.value = res.materials
    const temps = res.materials.temperature_records
    const preferred = temps.find((t) => t.记录编号 === 'TEMP-W3-T21') || temps[0]
    if (preferred) {
      reviewTempId.value = preferred.id
      correctionTargetId.value = preferred.id
    }
    const source18 = temps.find((t) => t.记录编号 === 'TEMP-W3-T18')
    correctionSourceId.value = source18 ? source18.id : null
    if (announce) showBanner('ok', `已核对 ${temps.length} 条可用同点温度、${excludedRows.value.length} 条排除记录`)
  })
}

async function loadReviews() {
  const res = await fetchReviews(form.pointCode)
  reviews.value = res.items
}

async function loadQueue() {
  const res = await fetchReportQueue()
  queue.value = res.items
}

async function loadLinkedReports() {
  const page = await listEntries('report_generate', { size: '200' })
  linkedReports.value = page.items.filter((r) => String(r['补偿复核编号'] ?? '').trim() !== '')
  if (!compareFirstId.value) {
    const first = linkedReports.value.find((r) => r.报告编号 === 'REPO-W3-01') || linkedReports.value[0]
    if (first) compareFirstId.value = Number(first.id)
  }
  if (!compareSecondId.value) {
    const second = linkedReports.value.find((r) => r.报告编号 === 'REPO-W3-02')
      || linkedReports.value.find((r) => r.报告编号 === 'REPO-W3-B1')
      || linkedReports.value[1]
    if (second) compareSecondId.value = Number(second.id)
  }
}

async function refreshAll() {
  await Promise.allSettled([loadReviews(), loadQueue(), loadLinkedReports()])
  showBanner('ok', '列表已刷新')
}

async function submitReview(autoComplete: boolean) {
  if (!reviewTempId.value) return
  await withBusy('review', async () => {
    const res = await createReview({
      point_code: form.pointCode,
      window_start: form.windowStart,
      window_end: form.windowEnd,
      bridge_name: form.bridgeName,
      temperature_record_id: Number(reviewTempId.value),
      reviewer: reviewForm.reviewer,
      idempotency_key: reviewForm.idempotencyKey || undefined,
      auto_complete: autoComplete,
    })
    showBanner('ok', res.message || '复核请求已提交')
    reviewForm.idempotencyKey = ''
    await loadReviews()
  })
}

async function completeOne(id: number) {
  await withBusy(`complete-${id}`, async () => {
    const res = await completeReview(id)
    showBanner('ok', res.message)
    await loadReviews()
  })
}

async function checkEligibility(id: number) {
  await withBusy(`elig-${id}`, async () => {
    const res = await reviewPublishability(id)
    eligMap.value = { ...eligMap.value, [id]: res.eligibility }
  })
}

async function newRound(id: number) {
  if (!window.confirm('将基于该窗口最新合法温度更正发起新一轮完整复核，原复核冻结并标记替代。是否继续？')) return
  await withBusy(`round-${id}`, async () => {
    const res = await createCorrectedRound(id)
    showBanner('ok', res.message)
    await loadReviews()
    await loadQueue()
  })
}

async function submitCorrection() {
  if (!correctionTargetId.value) return
  await withBusy('correction', async () => {
    const res = await submitCorrectionApi({
      point_code: form.pointCode,
      window_start: form.windowStart,
      window_end: form.windowEnd,
      bridge_name: form.bridgeName,
      corrected_temperature_c: Number(correctionForm.correctedTemperatureC),
      scale: correctionForm.scale,
      original_scale: correctionForm.originalScale,
      source: correctionForm.source,
      source_doc: correctionForm.sourceDoc,
      submitted_by: correctionForm.submittedBy,
      target_temperature_record_id: Number(correctionTargetId.value),
      correcting_temperature_record_id: correctionSourceId.value ?? undefined,
      idempotency_key: undefined,
    })
    showBanner('ok', res.message)
  })
}

async function createReportFromReview(r: Record<string, any>) {
  await withBusy(`report-${r.id}`, async () => {
    const res = await createReportForReview(r.id, {
      report_no: reportNoInput.value.trim() || undefined,
      compiler: reviewForm.reviewer,
    })
    const reportId = Number(res.report.id)
    // 创建后自动提交审核，使复核结论立即进入报告待审清单
    const action = await runReportAction('report_generate', reportId, '提交审核')
    if (!action.ok) throw new Error(action.message)
    reportNoInput.value = ''
    showBanner('ok', `${res.message}，并已提交审核进入待审清单（${res.report.报告编号}）`)
    await Promise.all([loadQueue(), loadLinkedReports(), loadReviews()])
  })
}

async function checkQueue(reportId: number) {
  await withBusy(`queue-check-${reportId}`, async () => {
    const res = await materialCheck(reportId)
    checkDetails.value = { ...checkDetails.value, [reportId]: res.check }
  })
}

async function submitLinkedReport(rp: Record<string, any>) {
  await withBusy(`submit-report-${rp.id}`, async () => {
    const res = await runReportAction('report_generate', Number(rp.id), '提交审核')
    if (!res.ok) throw new Error(res.message)
    showBanner('ok', `报告 ${rp.报告编号} 已提交审核`)
    await Promise.all([loadQueue(), loadLinkedReports()])
  })
}

async function publishLinkedReport(rp: Record<string, any>) {
  if (!window.confirm(`确认签发报告 ${rp.报告编号}？系统将先固化当前材料资格与待补责任评估。`)) return
  await withBusy(`publish-${rp.id}`, async () => {
    const action = await runReportAction('report_generate', Number(rp.id), '审核发布')
    if (!action.ok) throw new Error(action.message)
    const assessment = await recordIssuance(Number(rp.id), '审批员·周明')
    assessmentDetail.value = assessment.assessment
    showBanner('ok', `报告 ${rp.报告编号} 已确认签发；${assessment.assessment.qualification_code === 'complete_qualification' ? '签发资格完整' : '已记录待补责任'}`)
    await Promise.all([loadQueue(), loadLinkedReports()])
  })
}

async function viewAssessment(rp: Record<string, any>) {
  await withBusy(`assessment-${rp.id}`, async () => {
    const res = await materialCheck(Number(rp.id))
    assessmentDetail.value = rp['签发资格评估'] || res.check.existing_issuance_assessment || null
    if (!assessmentDetail.value) {
      const issued = await recordIssuance(Number(rp.id))
      assessmentDetail.value = issued.assessment
    }
  })
}

async function runCompare() {
  if (!compareFirstId.value || !compareSecondId.value) return
  await withBusy('compare', async () => {
    const res = await compareIssuances(Number(compareFirstId.value), Number(compareSecondId.value))
    comparison.value = res.comparison
  })
}

onMounted(async () => {
  try {
    await loadPoints()
    await Promise.allSettled([loadMaterials(), loadReviews(), loadQueue(), loadLinkedReports()])
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : '工作台初始化失败'
  }
})
</script>

<style scoped>
.comp-page { --comp-green: #175849; }
.banner { border-radius: 8px; padding: 10px 14px; margin: 12px 0; font-size: 13px; border: 1px solid; }
.banner.ok { background: #eef7f0; border-color: #b7d8c2; color: #166534; }
.banner.err { background: #fef3f2; border-color: #f3c2bd; color: #b42318; }
.scope-bar { align-items: flex-end; }
.scope-bar select, .field select, .field input, .compare-bar select, .report-no-input {
  width: 100%; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px; font: inherit; font-size: 13px; background: #fff;
}
.panel { background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 16px; margin: 14px 0; }
.panel h3 { margin: 0 0 12px; font-size: 16px; color: #192e27; display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.panel-hint { font-size: 12px; color: var(--muted); font-weight: 400; }
.material-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: 14px; }
.material-grid .panel { margin: 0; }
.action-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 14px; }
.form-panel { margin: 0; }
.field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); margin-bottom: 10px; flex: 1; }
.field.inline { min-width: 240px; }
.field-row { display: flex; gap: 12px; }
.check-field { display: flex; gap: 8px; align-items: flex-start; font-size: 12px; color: #344e40; margin: 6px 0 12px; }
.check-field input { margin-top: 2px; }
.button-row { display: flex; gap: 10px; flex-wrap: wrap; }
.source-cell { font-size: 12px; color: #344e40; }
.scale-note { display: block; color: #8a5a17; font-size: 11px; margin-top: 2px; }
.excluded-panel { border-color: #e3c9c5; }
.excluded-row { background: #fdf6f5; }
.reason-badge { display: inline-block; font-size: 11px; padding: 2px 8px; border-radius: 999px; background: #fdecea; color: #b42318; margin: 1px 4px 1px 0; white-space: nowrap; }
.reason-badge[data-code='out_of_window'] { background: #fff4e5; color: #b54708; }
.reason-badge[data-code='point_mismatch'] { background: #eef2ff; color: #3730a3; }
.reason-detail { font-size: 11px; color: #6b7280; line-height: 1.5; margin-top: 2px; }
.mono { font-family: 'IBM Plex Mono', ui-monospace, monospace; font-size: 12px; white-space: nowrap; }
.muted { color: var(--muted); font-size: 12px; }
.wrap-cell { min-width: 160px; white-space: normal; word-break: break-word; font-size: 12px; }
.verdict { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; background: #e6ede7; color: #344e40; }
.verdict[data-code='attention'] { background: #fff4e5; color: #b54708; }
.verdict[data-code='alarm'] { background: #fdecea; color: #b42318; }
.status-pill { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 12px; background: #e6ede7; color: #344e40; white-space: nowrap; }
.status-pill[data-status='复核中'] { background: #e0edff; color: #1d4ed8; }
.status-pill[data-status='已替代'] { background: #f1f3f5; color: #667085; }
.badge { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; white-space: nowrap; }
.badge-ok { background: #e7f6ec; color: #15803d; }
.badge-bad { background: #fdecea; color: #b42318; }
.badge-warn { background: #fff4e5; color: #b54708; }
.elig-box, .assessment-box { border: 1px solid var(--border); border-radius: 8px; background: #f8faf8; padding: 12px 14px; margin-top: 12px; }
.elig-box h4, .assessment-box h4 { margin: 0 0 8px; font-size: 14px; }
.elig-box ul { margin: 8px 0 0; padding-left: 18px; font-size: 12px; color: #475569; line-height: 1.7; }
.report-create-row { display: flex; gap: 12px; align-items: center; margin-bottom: 12px; flex-wrap: wrap; }
.report-no-input { max-width: 260px; }
.duty-box { margin-top: 8px; padding: 8px 10px; background: #fff7ed; border: 1px solid #fed7aa; border-radius: 6px; font-size: 12px; color: #7c2d12; line-height: 1.7; }
.duty-box span { display: block; }
.compare-bar { display: flex; gap: 12px; align-items: flex-end; flex-wrap: wrap; margin-bottom: 14px; }
.compare-arrow { font-size: 20px; color: var(--comp-green); padding-bottom: 10px; }
.delta-row { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 14px; }
.delta-chip { background: #e6ede7; border: 1px solid var(--border); border-radius: 999px; padding: 4px 12px; font-size: 12px; color: #344e40; }
.delta-chip.changed { background: #fff4e5; border-color: #f0c98a; color: #b54708; font-weight: 700; }
.compare-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }
.compare-card { border-radius: 10px; padding: 14px 16px; border: 1px solid var(--border); background: #fff; }
.compare-card.first { border-top: 3px solid #b54708; }
.compare-card.corrected { border-top: 3px solid #15803d; }
.compare-card h4 { margin: 0 0 8px; font-size: 15px; }
.compare-card p { font-size: 12px; line-height: 1.7; margin: 4px 0; color: #334155; }
.compare-conclusion { margin-top: 14px; padding: 12px 14px; background: #f1f6f2; border-radius: 8px; font-size: 13px; line-height: 1.8; color: #192e27; }
.scope-guarantee { font-size: 12px; color: var(--muted); line-height: 1.7; margin-top: 8px; }
@media (max-width: 720px) {
  .field-row { flex-direction: column; gap: 0; }
  .compare-bar { align-items: stretch; }
  .compare-arrow { display: none; }
}
</style>
