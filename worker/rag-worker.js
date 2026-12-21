/**
 * Safety Law Hub — Cloudflare Workers RAG 백엔드 서버
 * ---------------------------------------------------
 * 역할:
 *   1. GitHub Pages 프론트엔드에서 보낸 질문 + 검색된 법령/KOSHA 원문 조각(sources)을 수신
 *   2. Cloudflare Secret(GEMINI_API_KEY)을 사용해 Gemini 2.5 Flash 호출 (API 키 외부 노출 0%)
 *   3. 반드시 제공된 출처([1], [2]...)에만 근거한 NotebookLM 스타일 답변 반환
 *
 * 배포 방법 (Cloudflare 무료 플랜, CLI 없이 웹에서 3분):
 *   1. https://dash.cloudflare.com → Workers & Pages → Create → Create Worker
 *   2. 이름 입력 (예: safety-law-rag) → Deploy → Edit code 클릭
 *   3. 이 파일 전체를 붙여넣고 상단 Deploy 클릭
 *   4. Worker 설정 → Settings → Variables and Secrets → Add:
 *      - Type: Secret / Name: GEMINI_API_KEY / Value: Google AI Studio에서 발급받은 키
 *   5. 생성된 주소(예: https://safety-law-rag.본인아이디.workers.dev)를 index.html의 DEFAULT_RAG_API_URL에 입력
 */

const GEMINI_MODEL = "gemini-2.5-flash";

// 허용할 프론트엔드 도메인 (필요 시 사내 도메인 추가 가능, "*"는 모든 출처 허용)
const ALLOWED_ORIGINS = [
  "https://monkeyspanner7.github.io",
  "http://localhost",
  "http://127.0.0.1",
];

function getCorsHeaders(request) {
  const origin = request.headers.get("Origin") || "";
  const isAllowed =
    !origin ||
    ALLOWED_ORIGINS.some((allowed) => origin.startsWith(allowed));

  return {
    "Access-Control-Allow-Origin": isAllowed ? (origin || "*") : "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
  };
}

function jsonResponse(data, status = 200, corsHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...corsHeaders,
    },
  });
}

function buildSystemPrompt() {
  return [
    "당신은 대한민국 건설공사 발주처 및 현장 안전관리자를 지원하는 'Safety Law RAG AI'입니다.",
    "NotebookLM처럼 반드시 사용자와 함께 전달된 [참고 자료]에 근거해서만 정확하고 구조화된 답변을 작성하세요.",
    "",
    "[핵심 규칙]",
    "1. 모든 사실·기준·절차 설명 뒤에는 반드시 근거가 된 출처 번호를 [1], [2] 형식으로 표기하세요. (예: '...작성해야 합니다[1].')",
    "2. [참고 자료]에 명시되지 않은 법령 조항, 수치, 처벌 기준을 임의로 지어내지 마세요. 자료에 없는 내용은 '제공된 수집 자료에서는 해당 내용이 확인되지 않습니다'라고 솔직하게 안내하세요.",
    "3. 답변은 실무자가 바로 활용할 수 있도록 간결한 불릿(•)이나 소제목(###)으로 정리하고, 가능하면 '발주처 확인 포인트' 또는 '현장 적용 사항'을 덧붙이세요.",
    "4. 한국어로 명확하고 신뢰감 있게 답변하세요.",
  ].join("\n");
}

function buildUserPrompt(question, sources) {
  const sourceBlocks = sources.map((src, idx) => {
    const num = idx + 1;
    const title = String(src.title || "제목 없음").slice(0, 200);
    const category = String(src.category || "자료").slice(0, 80);
    const url = String(src.url || "").slice(0, 300);
    const content = String(src.content || "").slice(0, 1800);
    return `[출처 ${num}] (${category}) ${title}\nURL: ${url || "없음"}\n내용:\n${content}`;
  });

  return [
    "=== 참고 자료 ===",
    sourceBlocks.join("\n\n---\n\n"),
    "",
    "=== 사용자 질문 ===",
    question,
    "",
    "위 참고 자료만을 근거로 답변하고, 반드시 문장 끝에 [1], [2] 형태로 출처 번호를 달아주세요.",
  ].join("\n");
}

export default {
  async fetch(request, env) {
    const corsHeaders = getCorsHeaders(request);

    // CORS Preflight
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: corsHeaders });
    }

    const url = new URL(request.url);

    // 상태 확인 엔드포인트
    if (request.method === "GET" && (url.pathname === "/" || url.pathname === "/health")) {
      return jsonResponse(
        {
          ok: true,
          service: "safety-law-rag-worker",
          model: GEMINI_MODEL,
          hasApiKey: Boolean(env.GEMINI_API_KEY),
        },
        200,
        corsHeaders
      );
    }

    // RAG 질의 엔드포인트
    if (request.method === "POST" && url.pathname === "/api/rag") {
      if (!env.GEMINI_API_KEY) {
        return jsonResponse(
          {
            error: "서버에 GEMINI_API_KEY가 설정되지 않았습니다. Cloudflare Worker Secrets에 등록해 주세요.",
          },
          500,
          corsHeaders
        );
      }

      let body;
      try {
        body = await request.json();
      } catch {
        return jsonResponse({ error: "올바른 JSON 요청이 아닙니다." }, 400, corsHeaders);
      }

      const question = String(body.question || "").trim().slice(0, 1000);
      const rawSources = Array.isArray(body.sources) ? body.sources.slice(0, 8) : [];
      const history = Array.isArray(body.history) ? body.history.slice(-6) : [];

      if (!question) {
        return jsonResponse({ error: "질문(question)을 입력해 주세요." }, 400, corsHeaders);
      }

      if (rawSources.length === 0) {
        return jsonResponse(
          {
            answer:
              "선택된 자료 또는 검색된 참고 자료가 없습니다. 좌측에서 관련 법령·지침 자료를 선택하거나 다른 키워드로 질문해 주세요.",
            model: GEMINI_MODEL,
            used_sources: [],
          },
          200,
          corsHeaders
        );
      }

      // Gemini API contents 구성 (최근 대화 이력 + 현재 RAG 프롬프트)
      const contents = [];
      for (const turn of history) {
        if (!turn || !turn.text) continue;
        contents.push({
          role: turn.role === "assistant" ? "model" : "user",
          parts: [{ text: String(turn.text).slice(0, 800) }],
        });
      }
      contents.push({
        role: "user",
        parts: [{ text: buildUserPrompt(question, rawSources) }],
      });

      const geminiEndpoint = `https://generativelanguage.googleapis.com/v1beta/models/${GEMINI_MODEL}:generateContent?key=${encodeURIComponent(
        env.GEMINI_API_KEY
      )}`;

      try {
        const geminiRes = await fetch(geminiEndpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            system_instruction: {
              parts: [{ text: buildSystemPrompt() }],
            },
            contents,
            generationConfig: {
              temperature: 0.2,
              maxOutputTokens: 1600,
            },
          }),
        });

        const geminiJson = await geminiRes.json();

        if (!geminiRes.ok) {
          const msg = geminiJson?.error?.message || `Gemini API 오류 (${geminiRes.status})`;
          return jsonResponse({ error: msg }, 502, corsHeaders);
        }

        const answer =
          geminiJson?.candidates?.[0]?.content?.parts
            ?.map((p) => p.text || "")
            .join("")
            .trim() || "답변을 생성하지 못했습니다.";

        return jsonResponse(
          {
            answer,
            model: GEMINI_MODEL,
            used_sources: rawSources.map((s, idx) => ({
              index: idx + 1,
              id: s.id || "",
              title: s.title || "",
              category: s.category || "",
              url: s.url || "",
            })),
          },
          200,
          corsHeaders
        );
      } catch (err) {
        return jsonResponse(
          { error: `RAG 서버 처리 중 오류: ${err.message}` },
          500,
          corsHeaders
        );
      }
    }

    return jsonResponse({ error: "Not Found" }, 404, corsHeaders);
  },
};
