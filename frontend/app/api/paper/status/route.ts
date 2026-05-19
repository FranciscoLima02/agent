import { NextResponse } from 'next/server';

const BACKEND_URL = 'http://127.0.0.1:8000/api/paper/status';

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
      // PAPER_REALISM: SESSION_5 surface paper session endpoint failures without crashing the UI.
      { detail: `Backend unavailable while loading paper status: ${detail}` },
      { status: 503 },
    );
  }
}
