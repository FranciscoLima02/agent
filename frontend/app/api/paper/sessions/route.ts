import { NextRequest, NextResponse } from 'next/server';

const BACKEND_URL = 'http://127.0.0.1:8000/api/paper/sessions';

export async function GET() {
  try {
    const response = await fetch(BACKEND_URL, {
      method: 'GET',
      cache: 'no-store',
    });

    const text = await response.text();
    return new NextResponse(text, {
      status: response.status,
      headers: { 'Content-Type': response.headers.get('content-type') || 'application/json' },
    });
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    return NextResponse.json(
      // PAPER_REALISM: CMP_3 match the existing paper proxy pattern for session list fetches.
      { detail: `Backend unavailable while loading paper sessions: ${detail}` },
      { status: 503 },
    );
  }
}

export async function PATCH(request: NextRequest) {
  try {
    const body = await request.json();
    const sessionId = typeof body?.session_id === 'string' ? body.session_id : '';
    if (!sessionId) {
      return NextResponse.json(
        { detail: 'session_id is required for session updates' },
        { status: 400 },
      );
    }

    const response = await fetch(`${BACKEND_URL}/${encodeURIComponent(sessionId)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      cache: 'no-store',
    });

    const text = await response.text();
    return new NextResponse(text, {
      status: response.status,
      headers: { 'Content-Type': response.headers.get('content-type') || 'application/json' },
    });
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    return NextResponse.json(
      // PAPER_REALISM: NOTE_2 match the existing paper proxy pattern for session PATCH updates.
      { detail: `Backend unavailable while updating paper session: ${detail}` },
      { status: 503 },
    );
  }
}
