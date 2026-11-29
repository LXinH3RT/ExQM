import { createRouter, createWebHashHistory } from 'vue-router'

import Dashboard from './views/Dashboard.vue'
import Questions from './views/Questions.vue'
import Compose from './views/Compose.vue'
import Papers from './views/Papers.vue'
import PaperView from './views/PaperView.vue'
import Books from './views/Books.vue'
import Review from './views/Review.vue'
import Ingest from './views/Ingest.vue'
import Settings from './views/Settings.vue'

export default createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/', component: Dashboard },
    { path: '/questions', component: Questions },
    { path: '/compose', component: Compose },
    // 试卷管理页对外叫「组卷历史」：它列的是一份份出过的卷子，
    // 而不是一个可以直接编辑的「试卷」集合。名字对准它的真实用途。
    { path: '/papers', component: Papers },
    { path: '/papers/:id', component: PaperView, props: true },
    { path: '/books', component: Books },
    // 旧的 #/answers 已并入「待审核 → 待补答案」，留一条跳转避免旧链接 404
    { path: '/answers', redirect: '/review' },
    { path: '/review', component: Review },
    { path: '/ingest', component: Ingest },
    { path: '/settings', component: Settings },
  ],
})
