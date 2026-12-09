// RFC 9457 problem details as returned by the Cloudy API (stable `code`, optional extra members).
export class ApiProblem extends Error {
  constructor(
    public status: number,
    public code: string,
    public title: string,
    public extra: Record<string, unknown> = {},
  ) {
    super(title)
  }
}

export function isProblem(error: unknown, ...codes: string[]): error is ApiProblem {
  return error instanceof ApiProblem && (codes.length === 0 || codes.includes(error.code))
}
