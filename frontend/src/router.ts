import { createRouter, createWebHashHistory } from "vue-router";
import Overview from "./pages/Overview.vue";
import ProjectConfig from "./pages/ProjectConfig.vue";
import RunPage from "./pages/RunPage.vue";
import TestData from "./pages/TestData.vue";

export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: "/", name: "overview", component: Overview, meta: { title: "总览" } },
    { path: "/overview/:id", name: "overview-project", component: Overview, meta: { title: "总览" } },
    { path: "/projects", name: "projects", component: ProjectConfig, meta: { title: "项目配置" } },
    {
      path: "/projects/:id",
      name: "project",
      component: ProjectConfig,
      props: (route) => ({ projectId: String(route.params.id || "") }),
      meta: { title: "项目配置" },
    },
    { path: "/runs/:id", name: "run", component: RunPage, meta: { title: "本次运行" } },
    { path: "/test-data", name: "test-data", component: TestData, meta: { title: "测试数据" } },
    { path: "/:pathMatch(.*)*", redirect: "/" },
  ],
});
