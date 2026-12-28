import DefaultTheme from 'vitepress/theme'
import type { Theme } from 'vitepress'
import AtlasLayout from './components/AtlasLayout.vue'
import AtlasHome from './components/AtlasHome.vue'
import AtlasDocMeta from './components/AtlasDocMeta.vue'
import AtlasDiagramWall from './components/AtlasDiagramWall.vue'
import AtlasGallery from './components/AtlasGallery.vue'
import AtlasFigure from './components/AtlasFigure.vue'
import './style.css'

export default {
  extends: DefaultTheme,
  Layout: AtlasLayout,
  enhanceApp({ app }) {
    app.component('AtlasHome', AtlasHome)
    app.component('AtlasDocMeta', AtlasDocMeta)
    app.component('AtlasDiagramWall', AtlasDiagramWall)
    app.component('AtlasGallery', AtlasGallery)
    app.component('AtlasFigure', AtlasFigure)
  },
} satisfies Theme
