<script setup lang="ts">
import { computed, onMounted, reactive, ref } from "vue";
import { api, ApiError, apiBlob } from "../api";

type Verification = {
  status: "matched" | "not_found" | "mismatch";
  verified_at: string;
  tables: Array<{
    table: string;
    expected_rows: number;
    matched_rows: number;
    missing_rows: number;
    different_rows: number;
  }>;
};

type Generation = {
  id: string;
  batch_key: string;
  database: string;
  created_at: string;
  status: string;
  verification_status?: string;
  verification?: Verification;
  row_counts?: Record<string, number>;
  semantic_space_id?: number;
  planning_model?: string;
  artifacts?: string[];
  error?: string;
};

type History = { generations: Generation[]; next_offset: number | null };
type Group = { title: string; tables: Array<{ headers: string[]; rows: string[][] }> };

const root = "/api/data-generations";
const mode = ref<"new" | "reuse">("new");
const settings = reactive({
  prefix: "ATD", sku_count: 3, order_count: 5, line_quantity: 1, stock_quantity: 100, selling_price: "10.00",
});
const address = ref("");
const file = ref<File>();
const overrides = ref("");
const history = ref<Generation[]>([]);
const nextOffset = ref<number | null>(null);
const active = ref<Generation>();
const groups = ref<Group[]>([]);
const section = ref("");
const pending = ref("");
const error = ref("");
const activeGroup = computed(() => groups.value.find(group => group.title === section.value));
const count = computed(() => Object.values(active.value?.row_counts ?? {}).reduce((sum, value) => sum + value, 0));
const downloads = [
  ["generation.sql", "下载造数 SQL"], ["expected-data.md", "预期清单"],
  ["manifest.json", "资源清单"], ["verify.sql", "核验 SQL"],
];
const tableNames: Record<string, string> = {
  oms_warehouse: "实体仓", oms_virtual_warehouse: "虚拟仓", oms_express_strategy: "快递策略",
  oms_stock_dispatch_strategy: "配货策略", oms_store: "店铺", oms_product: "商品",
  oms_product_sku: "SKU", oms_stock: "库存余额", oms_sales_order: "销售订单",
  oms_sales_order_detail: "订单明细", oms_sales_order_sub: "订单副表", oms_sales_order_payment: "订单支付",
};

function status(record: Generation) {
  if (record.status === "failed") return "生成失败";
  if (record.status === "generating") return "生成中";
  switch (record.verification_status) {
    case "matched": return "核验匹配";
    case "not_found": return "未查到数据";
    case "mismatch": return "核验有差异";
    default: return "待人工执行";
  }
}

function localTime(value: string) {
  return new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hour12: false,
  }).format(new Date(value));
}

async function run(label: string, work: () => Promise<void>) {
  if (pending.value) return;
  pending.value = label;
  error.value = "";
  try {
    await work();
  } catch (err) {
    if (err instanceof ApiError && Array.isArray((err.body as { detail?: unknown })?.detail)) {
      const details = (err.body as { detail: Array<{ loc?: string[]; msg: string }> }).detail;
      error.value = details.map(item => (item.loc?.slice(1).join(".") ?? "") + " " + item.msg).join("，");
    } else {
      error.value = err instanceof Error ? err.message : String(err);
    }
  } finally {
    pending.value = "";
  }
}

async function refresh(offset = 0) {
  const result = await api<History>(`${root}?offset=${offset}`);
  history.value = offset === 0 ? result.generations : [...history.value, ...result.generations];
  nextOffset.value = result.next_offset;
}

async function select(item: Generation) {
  active.value = item;
  groups.value = [];
  section.value = "";
  if (item.status === "generated") {
    const result = await api<{ groups: Group[] }>(`${root}/${item.id}/expected`);
    groups.value = result.groups;
    section.value = result.groups[0]?.title ?? "";
  }
}

function choose(item: Generation) {
  return run("正在打开批次", async () => select(await api<Generation>(`${root}/${item.id}`)));
}

function changeFile(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0];
}

function submit() {
  return run("正在生成 SQL", async () => {
    let item: Generation;
    if (mode.value === "reuse") {
      const source = file.value;
      if (!source) throw new Error("请选择上一批导出的 SQL 文件");
      if (source.size > 8 * 1024 * 1024) throw new Error("SQL 文件不能超过 8 MiB");
      let body: BodyInit = source;
      const headers = { "Content-Type": "application/sql" };
      if (overrides.value.trim()) {
        let values: unknown;
        try {
          values = JSON.parse(overrides.value);
        } catch {
          throw new Error("覆盖参数须使用 JSON 对象");
        }
        if (!values || typeof values !== "object" || Array.isArray(values)) throw new Error("覆盖参数须使用 JSON 对象");
        body = JSON.stringify({ sql: await source.text(), overrides: values });
        headers["Content-Type"] = "application/json";
      }
      item = await api<Generation>(`${root}/reuse`, { method: "POST", body, headers });
    } else {
      const body = { ...settings, address: address.value.trim() ? { address: address.value.trim() } : null };
      item = await api<Generation>(root, { method: "POST", body: JSON.stringify(body) });
    }
    await select(item);
    await refresh();
  });
}

function download(name: string) {
  const item = active.value;
  if (!item) return;
  return run("正在准备下载", async () => {
    const blob = await apiBlob(`${root}/${item.id}/artifacts/${name}`);
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `${item.batch_key}-${name}`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
}

function verify() {
  const item = active.value;
  if (!item) return;
  return run("正在只读核验 SIT", async () => {
    const report = await api<Verification>(`${root}/${item.id}/verify`, { method: "POST" });
    active.value = { ...item, verification: report, verification_status: report.status };
    history.value = history.value.map(row => row.id === item.id ? { ...row, verification_status: report.status } : row);
  });
}

onMounted(() => run("正在读取历史", async () => {
  await refresh();
  if (history.value[0]) await select(await api<Generation>(`${root}/${history.value[0].id}`));
}));
</script>

<template>
  <div class="data-page">
    <header>
      <h1>测试数据</h1>
      <p class="lede">SIT · 生成基础档案、库存余额和新建订单 SQL，下载后由使用者执行。</p>
    </header>
    <div v-if="error" class="banner bad" role="alert">{{ error }}</div>
    <p v-if="pending" class="hint" role="status">{{ pending }}…</p>
    <div class="data-workbench">
      <aside class="panel">
        <div class="panel-head"><h2>批次历史</h2>
          <button type="button" class="btn secondary" :disabled="!!pending" @click="run('正在读取历史', () => refresh())">刷新</button>
        </div>
        <p v-if="!history.length && !pending" class="hint">暂无生成记录</p>
        <ul class="project-list">
          <li v-for="item in history" :key="item.id">
            <button :aria-current="item.id === active?.id" :disabled="!!pending" @click="choose(item)">
              <strong>{{ item.batch_key }}</strong>
              <small>{{ localTime(item.created_at) }} · {{ status(item) }}</small>
            </button>
          </li>
        </ul>
        <button v-if="nextOffset !== null" class="btn secondary more" :disabled="!!pending"
                @click="run('正在读取历史', () => refresh(nextOffset ?? 0))">更多批次</button>
      </aside>
      <div class="data-content">
        <section class="card">
          <div class="mode-tabs" aria-label="生成方式">
            <button type="button" class="btn" :class="mode === 'new' ? 'primary' : 'secondary'"
                    :aria-pressed="mode === 'new'" :disabled="!!pending" @click="mode = 'new'">新建批次</button>
            <button type="button" class="btn" :class="mode === 'reuse' ? 'primary' : 'secondary'"
                    :aria-pressed="mode === 'reuse'" :disabled="!!pending" @click="mode = 'reuse'">导入旧 SQL</button>
          </div>
          <form @submit.prevent="submit">
            <fieldset :disabled="!!pending">
              <legend>{{ mode === 'new' ? '基础订单模板' : '复用上次的参数' }}</legend>
              <div v-if="mode === 'new'" class="grid">
                <label>编码前缀 <input v-model.trim="settings.prefix" required pattern="[A-Za-z][A-Za-z0-9_]{0,9}" maxlength="10" /></label>
                <label>SKU 数量 <input v-model.number="settings.sku_count" type="number" min="1" max="20" required /></label>
                <label>订单数量 <input v-model.number="settings.order_count" type="number" min="1" max="100" required /></label>
                <label>每单商品数量 <input v-model.number="settings.line_quantity" type="number" min="1" max="1000" required /></label>
                <label>每 SKU 库存余额 <input v-model.number="settings.stock_quantity" type="number" min="0" max="1000000" required /></label>
                <label>销售单价 <input v-model.trim="settings.selling_price" inputmode="decimal" required /></label>
                <label class="wide">测试收货地址（可选） <input v-model="address" maxlength="4000" /></label>
              </div>
              <div v-else>
                <label>SQL 文件 <input type="file" accept=".sql,application/sql,text/plain" required @change="changeFile" /></label>
                <label class="override">覆盖参数（可选）
                  <textarea v-model="overrides" placeholder='{"prefix": "ATD", "order_count": 8}' />
                </label>
              </div>
              <div class="actions"><button type="submit" class="btn primary">
                {{ mode === 'new' ? '生成 SQL' : '生成新批 SQL' }}
              </button></div>
            </fieldset>
          </form>
        </section>

        <section v-if="active" class="card">
          <div class="panel-head"><h2>批次 {{ active.batch_key }}</h2><span>{{ status(active) }}</span></div>
          <p v-if="active.error" class="banner bad">{{ active.error }}</p>
          <template v-if="active.status === 'generated'">
            <p class="hint">
              {{ active.database }} · {{ count }} 条预期记录<span v-if="active.semantic_space_id"> · SemaCore 空间 {{ active.semantic_space_id }}</span>
              <span v-if="active.planning_model"> · {{ active.planning_model }}</span>
            </p>
            <div class="data-actions">
              <template v-for="[name, label] in downloads" :key="name">
                <button v-if="active.artifacts?.includes(name)" class="btn" :class="name === 'generation.sql' ? 'primary' : 'secondary'"
                        :disabled="!!pending" @click="download(name)">{{ label }}</button>
              </template>
              <button class="btn secondary" :disabled="!!pending" @click="verify">只读核验</button>
            </div>
            <div v-if="active.verification" class="verification">
              <h3>{{ status(active) }} · {{ localTime(active.verification.verified_at) }}</h3>
              <div class="data-table"><table>
                <thead><tr><th>数据</th><th>预期</th><th>匹配</th><th>缺失</th><th>值有差异</th></tr></thead>
                <tbody><tr v-for="row in active.verification.tables" :key="row.table">
                  <td>{{ tableNames[row.table] ?? row.table }}</td><td>{{ row.expected_rows }}</td>
                  <td>{{ row.matched_rows }}</td><td>{{ row.missing_rows }}</td><td>{{ row.different_rows }}</td>
                </tr></tbody>
              </table></div>
            </div>
            <section v-if="activeGroup" class="data-preview">
              <h3>预期数据</h3>
              <div class="mode-tabs" aria-label="预期数据分类">
                <button v-for="group in groups" :key="group.title" class="btn"
                        :class="section === group.title ? 'primary' : 'secondary'" :aria-pressed="section === group.title"
                        @click="section = group.title">{{ group.title }}</button>
              </div>
              <div v-for="(table, index) in activeGroup.tables" :key="index" class="data-table">
                <table>
                  <thead><tr><th v-for="header in table.headers" :key="header">{{ header }}</th></tr></thead>
                  <tbody><tr v-for="(row, rowIndex) in table.rows" :key="rowIndex">
                    <td v-for="(value, column) in row" :key="column">{{ value }}</td>
                  </tr></tbody>
                </table>
              </div>
            </section>
          </template>
        </section>
      </div>
    </div>
  </div>
</template>

<style scoped>
.data-workbench { display: grid; grid-template-columns: 205px minmax(0, 1fr); gap: 18px; margin-top: 18px; align-items: start; }
.data-content { display: grid; gap: 16px; min-width: 0; }
.panel-head h2 { margin: 0; }
.mode-tabs, .data-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.mode-tabs { margin-bottom: 12px; }
.more, .override, .verification, .data-preview { margin-top: 14px; }
.data-table { overflow-x: auto; margin-top: 8px; border: 1px solid var(--border); border-radius: 7px; }
table { border-collapse: collapse; width: 100%; font-size: 13px; }
th, td { padding: 8px 10px; text-align: left; white-space: nowrap; }
th { background: var(--bg); }
td { border-top: 1px solid var(--border); }
h3 { font-size: 14px; margin: 0 0 9px; }
@media (max-width: 740px) {
  .data-workbench { grid-template-columns: minmax(0, 1fr); }
  .project-list { max-height: 180px; overflow-y: auto; }
}
</style>
