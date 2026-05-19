import { NextRequest, NextResponse } from 'next/server';

const BACKEND_BASE = 'http://127.0.0.1:8000/api/paper/sessions';

function backendUrl(sessionId: string) {
  return `${BACKEND_BASE}/${encodeURIComponent(sessionId)}`;
}

export async function GET(_: NextRequest, { params }: { params: Promise<{ session_id: string }> }) {
  try {
    const { session_id } = await params;
    const response = await fetch(backendUrl(session_id), {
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
      // PAPER_REALISM: NOTE_2 single-session fetch proxy for comparator/editor parity.
      { detail: `Backend unavailable while loading paper session: ${detail}` },
      { status: 503 },
    );
  }
}

export async function PATCH(request: NextRequest, { params }: { params: Promise<{ session_id: string }> }) {
  try {
    const { session_id } = await params;
    const body = await request.text();
    const response = await fetch(backendUrl(session_id), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body,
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
      // PAPER_REALISM: NOTE_2 single-session PATCH proxy for note/label updates.
      { detail: `Backend unavailable while updating paper session: ${detail}` },
      { status: 503 },
    );
  }
}
