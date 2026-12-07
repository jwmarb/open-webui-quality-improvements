# Avatar sources

Every provider mark in `models/<family>/default.png` is the provider's own official
mark (or the publisher's, for a family that is a model rather than a company),
with one exception: `celeris` publishes no logo image, so its avatar is a vector
trace of the site favicon (see that row). The fourteen avatars below were replaced
on 2026-12-06 to retire the generic placeholder; each was normalised to a
256×256 RGBA PNG at authoring time.
The remaining families were already seeded from the curated `Model Providers`
folder.

These are trademarks of their respective owners, used only to identify the model
family in a self-hosted Open WebUI model picker.

| Family | Source | Notes |
| --- | --- | --- |
| `amazon` | [Amazon Web Services 2025.svg](https://commons.wikimedia.org/wiki/File:Amazon_Web_Services_2025.svg) (Wikimedia Commons) | AWS wordmark + smile, for the Amazon Nova family; on a white tile, source aspect preserved (1.5:1) |
| `baidu` | [Baidu HF org avatar](https://cdn-avatars.huggingface.co/v1/production/uploads/64f187a2cc1c03340ac30498/TYYUxK8xD1AxExFMWqbZD.png) | Verified org avatar (CDN URL) |
| `beam` | [reflection.ai](https://reflection.ai) icon | **Beam 1.0 is a Reflection model** (`reflection/beam-1.0-501b-a23b` on OpenRouter); mark is Reflection's ○● logo |
| `celeris` | [celeris.ai favicon-48.png](https://celeris.ai/favicon-48.png) | The site publishes no larger mark; the 48 px glyph was vectorised with `potrace`, recoloured and composited on the brand's off-white. A derivative of the favicon, not a published asset |
| `china-mobile` | [chinamobileltd.com apple-touch-icon.png](https://www.chinamobileltd.com/apple-touch-icon.png) | Official corporate site icon |
| `cohere` | [cohere.com apple-touch-icon.png](https://cohere.com/apple-touch-icon.png) | Official site icon |
| `ifm` | [IFM HF org avatar](https://cdn-avatars.huggingface.co/v1/production/uploads/69e0929c5731872fd66f3b3c/AHedSSAaCV5S09amCYaWF.webp) | Institute of Foundation Models, publisher of K2-Horizon (CDN URL) |
| `korea-telecom` | [KT_Logo.svg](https://commons.wikimedia.org/wiki/File:KT_Logo.svg) (Wikimedia Commons) | KT Corporation, publisher of Mi:dm; on a white tile |
| `moonshot` | [kimi.com/pwa-192.png](https://www.kimi.com/pwa-192.png) | Kimi/Moonshot AI official PWA icon |
| `nanbeige` | [github.com/nanbeige.png](https://github.com/nanbeige.png?size=256) | Org avatar, cross-checked against the `nanbeige` Hugging Face org |
| `sk-telecom` | [SK Telecom Icon (T brand)](https://commons.wikimedia.org/wiki/File:SK_Telecom_Icon_(T_brand)_(2008-2022).svg) (Wikimedia Commons) | Square T-brand icon; this is the 2008–2022 identity, kept because the HF org avatar (200×200) is a wide wordmark tile and sktelecom.com serves only a 48 px favicon |
| `tencent` | [github.com/tencent.png](https://github.com/tencent.png?size=256) | Org avatar, blue-on-white mark; clearer than the all-blue HF avatar |
| `upstage` | [upstage.ai symbol](https://upstage.ai/) | Official 256 px "upstage symbol" asset |
| `xai` | [x.ai/icon.png](https://x.ai/icon.png) | Official 512 px icon |

When adding a family, prefer, in order: the provider's own press/brand asset or
apple-touch-icon, the publisher's verified Hugging Face/GitHub org avatar,
Wikimedia Commons, then models.dev's provider logo (`/logos/<provider>.svg` — a
1421-byte sparkle path is the generic fallback and means "no logo"). Normalise
to a square PNG; Open WebUI 0.12.3 rejects SVG avatars.
