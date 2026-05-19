import { NextResponse } from 'next/server';

const BACKEND_URL = 'http://127.0.0.1:8000/agent/start';

export async function POST() {
  try {
    const response = await fetch(BACKEND_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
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
      { detail: `Backend unavailable while starting agent: ${detail}` },
      { status: 503 },
    );
  }
}
