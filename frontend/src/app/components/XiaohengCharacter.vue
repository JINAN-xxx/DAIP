<script setup lang="ts">
import { useId } from 'vue'

withDefaults(defineProps<{ animated?: boolean; expression?: 'idle' | 'happy' }>(), {
  animated: false,
  expression: 'idle'
})

const id = useId()
const paint = (name: string) => `url(#${id}-${name})`
</script>

<template>
  <svg
    class="xiaoheng-character"
    :class="{ 'is-animated': animated }"
    viewBox="0 0 240 270"
    fill="none"
    aria-hidden="true"
    focusable="false"
  >
    <defs>
      <radialGradient :id="id + '-shell'" cx=".34" cy=".24" r=".8">
        <stop stop-color="white" />
        <stop offset=".48" stop-color="#f6f7ff" />
        <stop offset=".78" stop-color="#dfdfff" />
        <stop offset=".94" stop-color="#b3aff5" />
        <stop offset="1" stop-color="#928be4" />
      </radialGradient>
      <radialGradient :id="id + '-visor'" cx=".43" cy=".82" r=".86">
        <stop stop-color="#44368d" />
        <stop offset=".6" stop-color="#211c52" />
        <stop offset=".88" stop-color="#161639" />
        <stop offset="1" stop-color="#38316c" />
      </radialGradient>
      <linearGradient :id="id + '-glass'" x2=".24" y2="1">
        <stop stop-color="#b9d4ff" stop-opacity=".55" />
        <stop offset=".82" stop-color="#767aff" stop-opacity="0" />
      </linearGradient>
      <linearGradient :id="id + '-violet'" x2=".32" y2="1">
        <stop stop-color="#c6baff" />
        <stop offset=".38" stop-color="#8976ff" />
        <stop offset=".77" stop-color="#5e44e6" />
        <stop offset="1" stop-color="#3924a3" />
      </linearGradient>
      <linearGradient :id="id + '-ear'" x2="0" y2="1">
        <stop stop-color="#7661eb" />
        <stop offset=".63" stop-color="#ae90ff" />
        <stop offset="1" stop-color="#ffbde9" />
      </linearGradient>
      <linearGradient :id="id + '-light'" x2="0" y2="1">
        <stop stop-color="#fbffff" />
        <stop offset=".6" stop-color="#9dfaff" />
        <stop offset="1" stop-color="#49d5ff" />
      </linearGradient>
      <radialGradient :id="id + '-shade'">
        <stop stop-color="#6352c7" stop-opacity=".32" />
        <stop offset="1" stop-color="#8c79f6" stop-opacity="0" />
      </radialGradient>
      <path :id="id + '-star'" d="M0-15Q2-2 13 0Q2 2 0 15Q-2 2-13 0Q-2-2 0-15Z" />
    </defs>

    <ellipse class="mascot-shadow" cx="122" cy="251" rx="68" ry="10" :fill="paint('shade')" />
    <g class="mascot-body">
      <!-- Comet tail and boots sit behind the suit. -->
      <path
        d="M154 208C207 226 218 179 208 174C190 166 212 199 159 190"
        :fill="paint('violet')"
        stroke="#6152c9"
        stroke-width="2"
      />
      <path
        d="M197 184C197 175 201 169 207 171C213 172 214 181 211 189Z"
        :fill="paint('light')"
        stroke="#9189e9"
        stroke-width="1.5"
      />
      <g :fill="paint('shell')" stroke="#9a90e7" stroke-width="2">
        <rect x="74" y="198" width="38" height="39" rx="18" transform="rotate(31 93 217)" />
        <rect x="134" y="198" width="37" height="42" rx="18" transform="rotate(-27 152 219)" />
        <path d="M80 161C66 187 68 211 87 219C109 230 151 225 163 210C173 196 164 168 153 158Z" />
      </g>
      <path d="M81 174Q111 202 166 184L156 157L83 159Z" fill="#6d54d6" opacity=".26" />
      <path
        d="M75 154Q70 172 83 178Q116 192 159 177Q171 173 162 153Z"
        :fill="paint('violet')"
        stroke="#6650e5"
        stroke-width="2"
      />
      <ellipse cx="111" cy="189" rx="14" ry="14" fill="#5f50d7" />
      <use :href="'#' + id + '-star'" transform="translate(111 189) scale(.76)" fill="#fff5a8" />
      <path
        d="M165 167C185 175 194 191 187 202C179 214 162 205 153 190C148 180 153 170 165 167Z"
        :fill="paint('shell')"
        stroke="#9489df"
        stroke-width="2"
      />

      <g class="character-head">
        <g transform="rotate(-5 118 114)">
          <rect x="15" y="86" width="39" height="55" rx="19" :fill="paint('violet')" />
          <!-- The ears and helmet share one continuous silhouette. -->
          <path
            d="M33 86C28 64 28 19 40 17C52 14 79 34 91 43C111 39 131 39 150 44C167 33 189 16 199 21C209 26 207 62 201 87C216 123 203 152 177 163C152 175 83 175 56 162C28 149 17 120 33 86Z"
            :fill="paint('shell')"
            stroke="#9e97ef"
            stroke-width="2.5"
          />
          <path
            d="M45 71Q37 47 43 31Q46 25 78 48Q56 57 45 71ZM166 49Q193 28 195 34Q198 47 189 72Q180 57 166 49Z"
            :fill="paint('ear')"
          />
          <path
            d="M44 83C56 61 75 51 105 49M121 49L129 50"
            stroke="white"
            stroke-width="6"
            stroke-linecap="round"
            opacity=".96"
          />
          <path
            d="M33 113C33 81 55 62 104 62C162 62 185 83 185 113C185 149 154 159 106 159C57 159 33 145 33 113Z"
            fill="white"
            stroke="#bfbafa"
            stroke-width="3"
          />
          <path
            d="M35 112C35 80 58 64 104 64C156 64 182 81 182 112C182 146 153 155 106 155C59 155 35 144 35 112Z"
            :fill="paint('visor')"
          />
          <path
            d="M41 109C41 72 83 64 123 69C136 71 150 75 159 82Q108 74 41 122Z"
            :fill="paint('glass')"
          />
          <path
            d="M49 93Q54 84 67 79"
            stroke="#e2eaff"
            stroke-width="4.5"
            stroke-linecap="round"
            opacity=".65"
          />
          <g class="character-eyes" :fill="paint('light')">
            <path
              v-if="expression === 'happy'"
              d="M65 111Q74 91 84 111M121 111Q132 91 142 111"
              fill="none"
              stroke="#acfbff"
              stroke-width="9"
              stroke-linecap="round"
            />
            <g v-else>
              <rect x="66" y="92" width="17" height="29" rx="8.5" />
              <rect x="123" y="92" width="18" height="29" rx="9" />
            </g>
          </g>
          <g fill="#ff97c4">
            <ellipse cx="59" cy="125" rx="10" ry="5" />
            <ellipse cx="149" cy="125" rx="11" ry="5" />
          </g>
          <path
            d="M91 123Q96 133 104 124Q111 133 118 123"
            stroke="#edffff"
            stroke-width="5"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
          <rect x="181" y="87" width="40" height="60" rx="20" fill="#5040b4" />
          <rect
            x="186"
            y="86"
            width="39"
            height="57"
            rx="19.5"
            :fill="paint('violet')"
            stroke="#7461dd"
            stroke-width="2"
          />
          <path
            d="M194 100Q197 93 206 93"
            stroke="white"
            stroke-width="3.5"
            stroke-linecap="round"
            opacity=".7"
          />
          <use :href="'#' + id + '-star'" transform="translate(206 115) scale(.9)" fill="white" />
        </g>
      </g>

      <g class="wave-arm">
        <path
          d="M32 179Q42 211 76 206C94 204 91 177 73 175L51 168Z"
          :fill="paint('shell')"
          stroke="#978de2"
          stroke-width="2.5"
        />
        <path d="M39 187Q56 191 63 172" stroke="#7762e5" stroke-width="7" stroke-linecap="round" />
        <g transform="rotate(-18 40 162)">
          <path
            d="M19 166C14 158 17 151 23 151C22 141 33 139 37 145C41 135 51 139 53 147C64 144 66 157 62 164C68 181 51 189 39 187C28 186 21 180 19 166Z"
            :fill="paint('shell')"
            stroke="#9186de"
            stroke-width="2.5"
          />
          <g fill="#f393bb">
            <path
              d="M31 173C31 168 37 162 41 162C46 162 53 169 51 174Q50 178 41 176Q31 179 31 173"
            />
            <circle cx="29" cy="158" r="3.6" />
            <circle cx="40" cy="153" r="3.8" />
            <circle cx="52" cy="157" r="3.6" />
          </g>
        </g>
      </g>
      <use :href="'#' + id + '-star'" transform="translate(13 60) scale(.8)" fill="#8c75ff" />
    </g>
  </svg>
</template>

<style scoped>
.xiaoheng-character {
  display: block;
  width: 100%;
  height: 100%;
  overflow: visible;
  pointer-events: none;
}
.mascot-body {
  filter: drop-shadow(0 5px 5px #39287d24);
}
.character-head {
  transform-origin: 118px 163px;
}
.character-eyes {
  filter: drop-shadow(0 0 5px #4de5ff9e);
  transform-box: fill-box;
  transform-origin: center;
}
.wave-arm {
  transform-origin: 73px 188px;
}
@media (prefers-reduced-motion: no-preference) {
  .is-animated .mascot-body {
    animation: character-breathe 4.6s ease-in-out infinite;
  }
  .is-animated .character-eyes {
    animation: character-blink 5.6s linear infinite;
  }
  .is-animated .mascot-shadow {
    transform-origin: 122px 251px;
    animation: character-shadow 4.6s ease-in-out infinite;
  }
}
@keyframes character-breathe {
  50% {
    transform: translateY(-7px);
  }
}
@keyframes character-shadow {
  50% {
    transform: scaleX(0.82);
    opacity: 0.64;
  }
}
@keyframes character-blink {
  0%,
  44%,
  48%,
  100% {
    transform: scaleY(1);
  }
  46% {
    transform: scaleY(0.1);
  }
}
</style>
