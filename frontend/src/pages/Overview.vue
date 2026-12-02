<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import { useRoute, useRouter } from "vue-router";
import { ApiError, api, type Project, type RunSummary } from "../api";

const statusText: Record<string, string> = {
  running: "执行中",
  review: "待确认",
  paused: "暂停",
  blocked: "阻塞",
  stopped: "已停止",
  complete: "报告已生成",
  interrupted: "已停下",
};

const stageText: Record<string, string> = {
  preflight: "前置检查",
  plan: "方案",
  baseline: "基线",
  execute: "执行",
  report: "报告",
};

const route = useRoute();
const router = useRouter();
const projects = ref<Project[]>([]);
const runs = ref<RunSummary[]>([]);
const loaded = ref(false);
const creating = ref(false);
const message = ref("");
const runsError = ref("");
let timer = 0;
let loadTicket = 0;

const selectedId = computed(() => String(route.params.id || ""));
const selected = computed(() => projects.value.find((item) => item.id === selectedId.value) ?? null);
const runsByProject = computed(() => {
  const grouped = new Map<string, RunSummary[]>();
  for (const project of projects.value) grouped.set(project.id, []);
  for (const run of runs.value) {
    grouped.get(run.project_id)?.push(run);
  }
  return grouped;
});
const selectedRuns = computed(() => runsByProject.value.get(selectedId.value) ?? []);
const stats = computed(() => {
  let active = 0;
  let blocked = 0;
  let complete = 0;
  for (const bucket of runsByProject.value.values()) {
    for (const run of bucket) {
      if (run.status === "running" || run.status === "review" || run.status === "paused") active += 1;
      else if (run.status === "blocked") blocked += 1;
      else if (run.status === "complete") complete += 1;
    }
  }
  return { projects: projects.value.length, active, blocked, complete };
});

function projectRuns(id: string): RunSummary[] {
  return runsByProject.value.get(id) ?? [];
}

function latestRun(id: string): RunSummary | null {
  return projectRuns(id)[0] ?? null;
}

function statusLabel(status: string): string {
  return statusText[status] || status || "—";
}

function stageLabel(stage: string): string {
  return stageText[stage] || stage || "—";
}

function hostOf(url: string): string {
  if (!url) return "未填测试站";
  try {
    return new URL(url).host || url;
  } catch {
    return url;
  }
}

function browserLabel(value: string): string {
  if (value === "chrome") return "Chrome";
  if (value === "edge") return "Edge";
  return "未选";
}

function shortCommit(value: string | null): string {
  if (!value) return "—";
  return value.slice(0, 7);
}

function clock(value: string): string {
  const date = new Date(value);
  if (!value || Number.isNaN(date.getTime())) return "—";
  const pad = (part: number) => String(part).padStart(2, "0");
  const day = `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
  return date.getFullYear() === new Date().getFullYear() ? day : `${date.getFullYear()}-${day}`;
}

function caseLine(run: RunSummary): string {
  if (!run.case_total) return "还没有用例";
  const counts = run.case_counts;
  const parts = [
    counts.passed ? `通过 ${counts.passed}` : "",
    counts.failed ? `失败 ${counts.failed}` : "",
    counts.blocked ? `阻塞 ${counts.blocked}` : "",
    counts.skipped ? `跳过 ${counts.skipped}` : "",
    counts.running ? `执行中 ${counts.running}` : "",
    counts.paused ? `暂停 ${counts.paused}` : "",
  ].filter(Boolean);
  return parts.length ? `${run.case_total} 个用例 · ${parts.join(" · ")}` : `${run.case_total} 个用例`;
}

function requirementTitle(run: RunSummary): string {
  return run.requirement?.title || "还没有需求";
}

function choose(id: string) {
  if (id !== selectedId.value) router.push(`/overview/${id}`);
}

async function createProject() {
  creating.value = true;
  message.value = "";
  try {
    const created = await api<Project>("/api/projects", { method: "POST", body: "{}" });
    await router.push(`/projects/${created.id}`);
  } catch (error) {
    message.value = error instanceof ApiError ? error.message : "新建失败";
  } finally {
    creating.value = false;
  }
}

function openRun(id: string) {
  router.push(`/runs/${id}`);
}

async function load() {
  const ticket = ++loadTicket;
  let projectData: { projects: Project[] };
  try {
    projectData = await api<{ projects: Project[] }>("/api/projects");
  } catch (error) {
    if (ticket !== loadTicket) return;
    message.value = error instanceof ApiError ? error.message : "读取项目失败";
    loaded.value = true;
    return;
  }
  if (ticket !== loadTicket) return;
  projects.value = projectData.projects;
  message.value = "";
  try {
    const runData = await api<{ runs: RunSummary[] }>("/api/runs");
    if (ticket !== loadTicket) return;
    runs.value = runData.runs;
    runsError.value = "";
  } catch (error) {
    if (ticket !== loadTicket) return;
    runsError.value = error instanceof ApiError && error.status === 404
      ? "运行列表还没有接上。重启验收平台后再看。"
      : error instanceof ApiError ? error.message : "读取运行失败";
  }
  loaded.value = true;
  if (!selectedId.value && projects.value[0]) {
    await router.replace(`/overview/${projects.value[0].id}`);
  }
}

function schedule() {
  window.clearTimeout(timer);
  if (document.visibilityState === "hidden") return;
  timer = window.setTimeout(async () => {
    await load();
    schedule();
  }, 4000);
}

function onVisibility() {
  if (document.visibilityState === "hidden") {
    window.clearTimeout(timer);
    return;
  }
  schedule();
}

onMounted(async () => {
  await load();
  document.addEventListener("visibilitychange", onVisibility);
  schedule();
});

onUnmounted(() => {
  window.clearTimeout(timer);
  document.removeEventListener("visibilitychange", onVisibility);
  loadTicket += 1;
});
</script>

<template>
  <div class="overview">
    <header class="overview-head">
      <div>
        <h1>总览</h1>
        <p class="lede">点一个项目，看它的配置和每一次运行。</p>
      </div>
      <button type="button" class="btn primary" :disabled="creating" @click="createProject">新建项目</button>
    </header>

    <p v-if="message" class="banner bad" role="alert">{{ message }}</p>
    <p v-else-if="!loaded" class="hint">正在读取…</p>

    <section v-if="loaded && !message" class="kpis" aria-label="运行概况">
      <article>
        <span>项目</span>
        <strong>{{ stats.projects }}</strong>
      </article>
      <article title="执行中、待确认、暂停">
        <span>进行中</span>
        <strong>{{ stats.active }}</strong>
      </article>
      <article>
        <span>阻塞</span>
        <strong>{{ stats.blocked }}</strong>
      </article>
      <article>
        <span>报告已生成</span>
        <strong>{{ stats.complete }}</strong>
      </article>
    </section>

    <div v-if="loaded && !message && projects.length === 0" class="card empty">
      <h2>还没有项目</h2>
      <p>先到项目配置里新建一个，填好仓库和测试站，再回来看运行。</p>
      <router-link class="btn primary" to="/projects">去项目配置</router-link>
    </div>

    <div v-else-if="loaded && !message" class="overview-split">
      <aside class="overview-projects" aria-label="项目">
        <div class="panel-head">
          <h2>项目</h2>
          <button type="button" class="btn secondary" :disabled="creating" @click="createProject">新建</button>
        </div>
        <button
          v-for="project in projects"
          :key="project.id"
          type="button"
          class="project-card"
          :aria-current="project.id === selected?.id ? 'true' : undefined"
          @click="choose(project.id)"
        >
          <span class="project-card-top">
            <strong>{{ project.name || "未命名项目" }}</strong>
            <span class="pill" :data-status="latestRun(project.id)?.status || ''">
              {{ latestRun(project.id) ? statusLabel(latestRun(project.id)?.status || "") : "还没有运行" }}
            </span>
          </span>
          <small>{{ project.branch || "未填分支" }} · {{ hostOf(project.base_url) }}</small>
          <small>{{ projectRuns(project.id).length }} 次运行</small>
        </button>
      </aside>

      <section v-if="!selectedId" class="card empty">
        <p class="hint">正在打开项目…</p>
      </section>
      <section v-else-if="!selected" class="card empty">
        <h2>找不到这个项目</h2>
        <p>从左边再点一个项目。</p>
      </section>

      <section v-else class="card overview-detail" :aria-label="selected.name || '项目'">
        <div class="form-head">
          <div>
            <h2>{{ selected.name || "未命名项目" }}</h2>
            <p class="lede">{{ selected.id }} · {{ selectedRuns.length }} 次运行</p>
          </div>
          <router-link class="btn secondary" :to="`/projects/${selected.id}`">编辑配置</router-link>
        </div>

        <dl class="facts compact">
          <div>
            <dt>本地仓库</dt>
            <dd :title="selected.repo_path">{{ selected.repo_path || "未填写" }}</dd>
          </div>
          <div>
            <dt>前端仓库</dt>
            <dd :title="selected.front_repo_path">{{ selected.front_repo_path || "未填写" }}</dd>
          </div>
          <div>
            <dt>分支</dt>
            <dd :title="selected.branch">{{ selected.branch || "—" }}</dd>
          </div>
          <div>
            <dt>工作区</dt>
            <dd :title="selected.current_commit || ''">{{ selected.current_branch || "—" }} · {{ shortCommit(selected.current_commit) }}</dd>
          </div>
          <div>
            <dt>测试站</dt>
            <dd :title="selected.base_url">{{ selected.base_url || "未填写" }}</dd>
          </div>
          <div>
            <dt>库名单</dt>
            <dd :title="selected.allowed_databases.join('、')">{{ selected.allowed_databases.length ? selected.allowed_databases.join("、") : "未填写" }}</dd>
          </div>
          <div>
            <dt>写入白名单</dt>
            <dd :title="(selected.writable_databases ?? []).join('、')">{{ (selected.writable_databases ?? []).length ? (selected.writable_databases ?? []).join("、") : "空，不能写库" }}</dd>
          </div>
          <div>
            <dt>执行浏览器</dt>
            <dd>{{ browserLabel(selected.product_browser) }}</dd>
          </div>
          <div>
            <dt>云效入口</dt>
            <dd :title="selected.yunxiao_entry">{{ selected.yunxiao_entry || "未填写" }}</dd>
          </div>
          <div>
            <dt>令牌</dt>
            <dd>{{ selected.token_configured ? "已配置" : "未配置" }}</dd>
          </div>
        </dl>
        <p v-if="selected.git_error" class="warn">{{ selected.git_error }}</p>

        <h2 class="run-heading">运行</h2>
        <p v-if="runsError" class="banner bad" role="alert">{{ runsError }}</p>
        <p v-else-if="selectedRuns.length === 0" class="hint">这个项目还没有运行。</p>
        <div v-else class="run-table-wrap">
          <table class="runs">
            <thead>
              <tr>
                <th>需求</th>
                <th>状态</th>
                <th>阶段</th>
                <th>用例</th>
                <th>更新</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="run in selectedRuns"
                :key="run.id"
                tabindex="0"
                :aria-label="`${requirementTitle(run)}，${statusLabel(run.status)}`"
                @click="openRun(run.id)"
                @keydown.enter.prevent="openRun(run.id)"
              >
                <td>
                  <strong>{{ requirementTitle(run) }}</strong>
                  <small>{{ run.requirement?.id || run.id }}</small>
                </td>
                <td><span class="pill" :data-status="run.status">{{ statusLabel(run.status) }}</span></td>
                <td>{{ stageLabel(run.stage) }}</td>
                <td>{{ caseLine(run) }}</td>
                <td>{{ clock(run.updated_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </div>
  </div>
</template>
