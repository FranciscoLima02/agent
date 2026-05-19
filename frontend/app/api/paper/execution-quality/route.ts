import { NextRequest, NextResponse } from 'next/server';

const BACKEND_BASE = 'http://127.0.0.1:8000/api/paper/execution-quality';

export async function GET(request: NextRequest) {
  try {
    const upstream = new URL(BACKEND_BASE);
    request.nextUrl.searchParams.forEach((value, key) => {
      // PAPER_REALISM: SESSION_4 forward execution-quality queries to the backend endpoint with the same params.
      upstream.searchParams.set(key, value);
    });

    const response = await fetch(upstream.toString(), {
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
      { detail: `Backend unavailable while loading execution quality: ${detail}` },
      { status: 503 },
    );
  }
}
