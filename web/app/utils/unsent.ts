/** Changes made here that the server does not have yet (Flow, D-206): asked about before signing out. */
export const unsentChanges = ref(0)
/** Messages written about a task that the server does not have yet, with their files (D-208). */
export interface OutgoingFile { id: string; file: File; url: string | null }
export interface OutgoingMessage { id: string; author: string; task: string; text: string; files: OutgoingFile[]; at: string; error: string | null }
export const flowOutgoing = shallowRef<OutgoingMessage[]>([])
/** Run when the person signs out: what an app keeps in this tab must not outlive the session. */
export const onSignOut = new Set<() => void>()
/** Run when Flow's data belongs to somebody else from now on: signed out, or another account in the same tab. */
export const onFlowForget = new Set<() => void>()
/** The words searched for in Flow; kept out of the address, which servers log. */
export const flowSearch = ref('')
