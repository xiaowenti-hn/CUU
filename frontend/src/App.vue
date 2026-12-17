<script setup lang="ts">
import { computed, watch } from "vue";
import { useRoute } from "vue-router";

const route = useRoute();
const section = computed(() => String(route.meta.title || "总览"));
const onOverview = computed(() => route.path === "/" || route.path.startsWith("/overview"));
const onProjects = computed(() => route.path.startsWith("/projects"));

watch(section, (title) => {
  document.title = `验收平台 · ${title}`;
}, { immediate: true });
</script>

<template>
  <div class="shell">
    <header class="topbar">
      <div class="brand">
        <strong>验收平台</strong>
        <span>{{ section }}</span>
      </div>
      <nav class="top-nav" aria-label="页面">
        <router-link to="/" :class="{ current: onOverview }">总览</router-link>
        <router-link to="/projects" :class="{ current: onProjects }">项目配置</router-link>
        <router-link to="/test-data" active-class="current">测试数据</router-link>
      </nav>
      <p class="top-status">本机 · 127.0.0.1:8876</p>
    </header>
    <main>
      <router-view />
    </main>
  </div>
</template>
