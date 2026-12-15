/**
 * Every diagram type this Mermaid build can render, with the signals used to pick
 * one from a plain-language request and a starter template to build on.
 *
 * Matching signals, all lower-case:
 *   `strong`   — terms that on their own point at this diagram type (3 points)
 *   `keywords` — supporting terms that only nudge (1 point)
 *   `phrases`  — substring matches on how people actually phrase the request (3 points)
 * Naming the type outright scores 6, which always wins.
 */
export const CATALOG = [
  {
    id: "flowchart",
    label: "Flowchart",
    header: "flowchart",
    use: "Steps, branches and decisions in a process or system.",
    strong: ["flowchart", "workflow", "process", "decision", "pipeline"],
    keywords: [
      "flow", "flowchart", "process", "step", "steps", "pipeline", "workflow",
      "decision", "branch", "if", "logic", "algorithm", "path", "route", "stage",
    ],
    phrases: ["how it works", "decision tree", "control flow", "data flow", "step by step"],
    template: `flowchart TD
    A[Start] --> B{Is it valid?}
    B -- Yes --> C[Process it]
    B -- No --> D[Reject]
    C --> E[Done]
    D --> E`,
  },
  {
    id: "sequence",
    label: "Sequence diagram",
    header: "sequenceDiagram",
    use: "Ordered messages between participants over time — APIs, protocols, handshakes.",
    strong: ["sequence", "request", "response", "api", "handshake", "protocol", "rpc", "webhook", "roundtrip"],
    keywords: [
      "sequence", "request", "response", "api", "call", "calls", "message",
      "messages", "protocol", "handshake", "interaction", "client", "server",
      "auth", "oauth", "roundtrip", "rpc", "webhook",
    ],
    phrases: ["talks to", "calls the", "back and forth", "request flow", "login flow"],
    template: `sequenceDiagram
    autonumber
    participant C as Client
    participant S as Server
    participant D as Database

    C->>S: POST /login
    S->>D: find user
    D-->>S: user record
    S-->>C: 200 + token`,
  },
  {
    id: "class",
    label: "Class diagram",
    header: "classDiagram",
    use: "Types, fields, methods and inheritance in object-oriented code.",
    strong: ["class", "classes", "oop", "inheritance", "interface", "uml", "extends", "implements", "composition"],
    keywords: [
      "class", "classes", "object", "oop", "inheritance", "interface", "method",
      "attribute", "type", "types", "model", "schema", "uml", "abstract",
      "extends", "implements", "composition",
    ],
    phrases: ["class hierarchy", "object model", "domain model", "type hierarchy"],
    template: `classDiagram
    class Animal {
        +String name
        +int age
        +speak() void
    }
    class Dog {
        +fetch() void
    }
    class Cat {
        +scratch() void
    }
    Animal <|-- Dog
    Animal <|-- Cat`,
  },
  {
    id: "state",
    label: "State diagram",
    header: "stateDiagram-v2",
    use: "The states something can be in and what moves it between them.",
    strong: ["state", "states", "transition", "transitions", "lifecycle", "fsm", "machine"],
    keywords: [
      "state", "states", "transition", "machine", "lifecycle", "status",
      "mode", "fsm", "idle", "pending", "event",
    ],
    phrases: ["state machine", "state transitions", "status changes", "order lifecycle"],
    template: `stateDiagram-v2
    [*] --> Idle
    Idle --> Loading: fetch
    Loading --> Ready: success
    Loading --> Error: failure
    Error --> Loading: retry
    Ready --> [*]`,
  },
  {
    id: "er",
    label: "Entity relationship diagram",
    header: "erDiagram",
    use: "Database tables and how records relate — one-to-many, many-to-many.",
    strong: ["database", "table", "tables", "entity", "entities", "schema", "sql", "erd", "foreign"],
    keywords: [
      "database", "table", "tables", "entity", "entities", "relationship",
      "schema", "sql", "foreign", "key", "normalize", "record", "column", "erd",
    ],
    phrases: ["database schema", "data model", "one to many", "many to many", "er diagram"],
    template: `erDiagram
    CUSTOMER ||--o{ ORDER : places
    ORDER ||--|{ LINE_ITEM : contains
    PRODUCT ||--o{ LINE_ITEM : "appears in"

    CUSTOMER {
        int id PK
        string email
    }
    ORDER {
        int id PK
        int customer_id FK
        datetime placed_at
    }`,
  },
  {
    id: "journey",
    label: "User journey",
    header: "journey",
    use: "The steps a user goes through, scored by how each one feels.",
    strong: ["journey", "onboarding", "ux", "persona", "touchpoint", "satisfaction"],
    keywords: [
      "journey", "experience", "ux", "onboarding", "satisfaction", "persona",
      "touchpoint", "customer", "user", "sentiment", "friction",
    ],
    phrases: ["user journey", "customer journey", "user experience", "onboarding flow"],
    template: `journey
    title Signing up for the product
    section Discover
      Land on homepage: 4: Visitor
      Read the docs: 3: Visitor
    section Sign up
      Create account: 2: Visitor
      Verify email: 1: Visitor
    section First value
      Import data: 4: User
      See first result: 5: User`,
  },
  {
    id: "gantt",
    label: "Gantt chart",
    header: "gantt",
    use: "Tasks laid out on a calendar with durations and dependencies.",
    strong: ["gantt", "schedule", "deadline", "milestone", "sprint", "roadmap", "duration"],
    keywords: [
      "gantt", "schedule", "timeline", "project", "plan", "deadline", "milestone",
      "sprint", "roadmap", "duration", "week", "weeks", "month", "months", "task",
    ],
    phrases: ["project plan", "project schedule", "release plan", "who does what when"],
    template: `gantt
    title Q3 delivery plan
    dateFormat YYYY-MM-DD
    axisFormat %b %d

    section Design
        Research        :done,   des1, 2026-07-01, 10d
        Wireframes      :active, des2, after des1, 7d
    section Build
        API             :        dev1, after des2, 14d
        Frontend        :        dev2, after des2, 21d
    section Launch
        Beta            :milestone, after dev2, 0d`,
  },
  {
    id: "pie",
    label: "Pie chart",
    header: "pie",
    use: "Parts of a single whole, as percentages.",
    strong: ["pie", "percentage", "percent", "proportion", "share", "breakdown"],
    keywords: [
      "pie", "share", "percentage", "percent", "proportion", "breakdown",
      "split", "distribution", "composition", "slice",
    ],
    phrases: ["market share", "share of", "how much of", "split between"],
    template: `pie showData
    title Where traffic comes from
    "Organic search" : 45
    "Direct" : 25
    "Referral" : 18
    "Social" : 12`,
  },
  {
    id: "quadrant",
    label: "Quadrant chart",
    header: "quadrantChart",
    use: "Items scored on two axes and sorted into four quadrants.",
    strong: ["quadrant", "matrix", "prioritize", "prioritization", "eisenhower"],
    keywords: [
      "quadrant", "matrix", "prioritize", "prioritization", "effort", "impact",
      "urgent", "important", "eisenhower", "tradeoff", "compare", "score",
    ],
    phrases: ["effort vs impact", "risk vs reward", "2x2", "prioritization matrix"],
    template: `quadrantChart
    title Effort vs impact
    x-axis Low effort --> High effort
    y-axis Low impact --> High impact
    quadrant-1 Major projects
    quadrant-2 Quick wins
    quadrant-3 Skip
    quadrant-4 Thankless
    Search revamp: [0.75, 0.8]
    Dark mode: [0.25, 0.6]
    Tooltip fixes: [0.2, 0.2]`,
  },
  {
    id: "requirement",
    label: "Requirement diagram",
    header: "requirementDiagram",
    use: "Formal requirements and the parts that satisfy or verify them.",
    strong: ["requirement", "requirements", "traceability", "sysml"],
    keywords: [
      "requirement", "requirements", "spec", "specification", "compliance",
      "traceability", "verify", "verification", "satisfies", "sysml", "safety",
    ],
    phrases: ["requirements traceability", "must satisfy", "acceptance criteria"],
    template: `requirementDiagram
    requirement auth_req {
        id: 1
        text: Users must authenticate before access.
        risk: high
        verifymethod: test
    }

    element login_service {
        type: service
    }

    login_service - satisfies -> auth_req`,
  },
  {
    id: "gitgraph",
    label: "Git graph",
    header: "gitGraph",
    use: "Commits, branches and merges on a version-control timeline.",
    strong: ["git", "gitflow", "commit", "commits", "merge", "rebase", "cherry"],
    keywords: [
      "git", "branch", "branches", "commit", "commits", "merge", "rebase",
      "release", "tag", "version", "gitflow", "checkout", "cherry",
    ],
    phrases: ["branching strategy", "git history", "release branches", "merge flow"],
    template: `gitGraph
    commit id: "init"
    branch develop
    checkout develop
    commit id: "feature work"
    branch feature/search
    commit id: "search v1"
    checkout develop
    merge feature/search
    checkout main
    merge develop tag: "v1.0"`,
  },
  {
    id: "c4",
    label: "C4 context diagram",
    header: "C4Context",
    use: "Software architecture at the C4 levels — people, systems, containers.",
    strong: ["c4", "context", "container", "landscape", "enterprise"],
    keywords: [
      "c4", "architecture", "context", "container", "component", "system",
      "boundary", "external", "landscape", "enterprise",
    ],
    phrases: ["system context", "c4 model", "architecture overview", "system landscape"],
    template: `C4Context
    title System context for the booking platform

    Person(customer, "Customer", "Books tickets online")
    System(booking, "Booking platform", "Handles search and checkout")
    System_Ext(payments, "Payment provider", "Processes card payments")

    Rel(customer, booking, "Searches and books")
    Rel(booking, payments, "Charges card", "HTTPS")`,
  },
  {
    id: "mindmap",
    label: "Mind map",
    header: "mindmap",
    use: "A central idea branching into sub-ideas — brainstorming, note structure.",
    strong: ["mindmap", "brainstorm", "ideas", "outline"],
    keywords: [
      "mindmap", "brainstorm", "idea", "ideas", "concept", "outline", "notes",
      "topic", "topics", "tree", "hierarchy", "categorize", "organize",
    ],
    phrases: ["mind map", "brain dump", "break down the topic", "ideas around"],
    template: `mindmap
  root((Product launch))
    Research
      User interviews
      Competitor scan
    Build
      API
      Web app
    Launch
      Docs
      Announcement`,
  },
  {
    id: "timeline",
    label: "Timeline",
    header: "timeline",
    use: "Events in chronological order, grouped by period.",
    strong: ["timeline", "history", "chronology", "chronological", "era", "evolution", "milestones"],
    keywords: [
      "timeline", "history", "chronology", "era", "year", "years", "evolution",
      "milestones", "when", "past", "roadmap",
    ],
    phrases: ["over time", "history of", "in chronological order", "year by year"],
    template: `timeline
    title History of the project
    2023 : Prototype
         : First internal demo
    2024 : Public beta
    2025 : v1.0 release
         : 10k users
    2026 : Plugin ecosystem`,
  },
  {
    id: "sankey",
    label: "Sankey diagram",
    header: "sankey-beta",
    use: "Flow volumes splitting and merging between stages — energy, budget, funnels.",
    strong: ["sankey", "funnel", "conversion", "allocation"],
    keywords: [
      "sankey", "flow", "energy", "budget", "funnel", "conversion", "volume",
      "throughput", "source", "loss", "waste", "allocation",
    ],
    phrases: ["where the money goes", "flows into", "conversion funnel", "energy flow"],
    template: `sankey-beta
Marketing,Signups,1200
Referral,Signups,600
Signups,Activated,900
Signups,Churned,900
Activated,Paying,300
Activated,Free,600`,
  },
  {
    id: "xychart",
    label: "XY chart",
    header: "xychart-beta",
    use: "Numeric series as bars or lines — trends, revenue, benchmarks.",
    strong: ["bar", "line", "trend", "revenue", "growth", "plot", "benchmark"],
    keywords: [
      "chart", "graph", "bar", "line", "trend", "revenue", "growth", "metric",
      "metrics", "series", "axis", "plot", "benchmark", "over", "monthly", "quarterly",
    ],
    phrases: ["bar chart", "line chart", "over the last", "month over month", "plot the"],
    template: `xychart-beta
    title "Monthly revenue (k USD)"
    x-axis [jan, feb, mar, apr, may, jun]
    y-axis "Revenue" 0 --> 120
    bar [42, 55, 61, 78, 95, 110]
    line [42, 55, 61, 78, 95, 110]`,
  },
  {
    id: "block",
    label: "Block diagram",
    header: "block-beta",
    use: "Boxes on a grid — layouts, memory maps, layered architecture.",
    strong: ["block", "layers", "tier", "grid"],
    keywords: [
      "block", "layer", "layers", "grid", "layout", "stack", "tier", "module",
      "modules", "arrangement", "column", "columns",
    ],
    phrases: ["block diagram", "layered architecture", "high level boxes"],
    template: `block-beta
    columns 3
    ingest["Ingest"] transform["Transform"] serve["Serve"]
    space:3
    storage["Object storage"]:3
    ingest --> transform
    transform --> serve
    transform --> storage`,
  },
  {
    id: "packet",
    label: "Packet diagram",
    header: "packet-beta",
    use: "Bit and byte layout of a binary format or network packet.",
    strong: ["packet", "bits", "bytes", "tcp", "udp", "binary", "wire"],
    keywords: [
      "packet", "bit", "bits", "byte", "bytes", "header", "protocol", "binary",
      "frame", "tcp", "udp", "ip", "wire", "encoding", "offset",
    ],
    phrases: ["packet structure", "binary format", "wire format", "bit layout"],
    template: `packet-beta
0-15: "Source port"
16-31: "Destination port"
32-63: "Sequence number"
64-95: "Acknowledgment number"
96-99: "Data offset"
100-105: "Reserved"
106-111: "Flags"
112-127: "Window"`,
  },
  {
    id: "kanban",
    label: "Kanban board",
    header: "kanban",
    use: "Work items sitting in columns — backlog, in progress, done.",
    strong: ["kanban", "backlog", "wip", "board"],
    keywords: [
      "kanban", "board", "backlog", "todo", "wip", "progress", "done", "ticket",
      "tickets", "card", "cards", "sprint", "column", "assigned",
    ],
    phrases: ["kanban board", "task board", "in progress", "sprint board"],
    template: `kanban
    Backlog
        t1[Rework onboarding copy]
        t2[Add audit log]
    In progress
        t3[Search relevance fix]@{ assigned: 'sam' }
    Review
        t4[Billing webhook]
    Done
        t5[Upgrade dependencies]`,
  },
  {
    id: "architecture",
    label: "Architecture diagram",
    header: "architecture-beta",
    use: "Cloud and service topology — groups, services, and the links between them.",
    strong: ["architecture", "infrastructure", "microservice", "microservices", "kubernetes", "aws", "topology", "deployment"],
    keywords: [
      "architecture", "infrastructure", "cloud", "service", "services",
      "deployment", "topology", "microservice", "microservices", "aws", "kubernetes",
      "vpc", "queue", "storage", "network",
    ],
    phrases: ["cloud architecture", "service topology", "infrastructure diagram", "how services connect"],
    template: `architecture-beta
    group api(cloud)[API tier]

    service gateway(internet)[Gateway] in api
    service app(server)[App server] in api
    service db(database)[Postgres] in api
    service files(disk)[Object store] in api

    gateway:R --> L:app
    app:R --> L:db
    app:B --> T:files`,
  },
  {
    id: "radar",
    label: "Radar chart",
    header: "radar-beta",
    use: "Several things compared across the same set of dimensions.",
    strong: ["radar", "spider", "competency", "dimensions"],
    keywords: [
      "radar", "spider", "skill", "skills", "competency", "dimension",
      "dimensions", "profile", "strengths", "coverage", "rating", "compare",
    ],
    phrases: ["radar chart", "spider chart", "skill profile", "across dimensions"],
    template: `radar-beta
    title Team capability profile
    axis speed["Speed"], quality["Quality"], cost["Cost"]
    axis support["Support"], docs["Docs"]

    curve us["Our team"]{80, 90, 60, 70, 85}
    curve them["Competitor"]{95, 60, 80, 50, 40}

    max 100
    min 0`,
  },
  {
    id: "treemap",
    label: "Treemap",
    header: "treemap-beta",
    use: "Nested proportions — area shows size within a hierarchy.",
    strong: ["treemap", "nested", "allocation"],
    keywords: [
      "treemap", "nested", "proportion", "size", "disk", "usage", "budget",
      "allocation", "hierarchy", "area", "spend",
    ],
    phrases: ["tree map", "space used by", "budget breakdown", "nested sizes"],
    template: `treemap-beta
"Cloud spend"
    "Compute"
        "Web tier": 4200
        "Batch jobs": 1800
    "Storage"
        "Object store": 900
        "Backups": 450
    "Network"
        "Egress": 700`,
  },
  {
    id: "venn",
    label: "Venn diagram",
    header: "venn-beta",
    use: "Overlapping sets and what falls into the intersections.",
    strong: ["venn", "overlap", "intersection", "union"],
    keywords: [
      "venn", "overlap", "intersection", "union", "set", "sets", "common",
      "shared", "difference", "both",
    ],
    phrases: ["venn diagram", "what they have in common", "overlap between"],
    template: `venn-beta
    title Where the teams overlap
    set design ["Design"]: 12
    set eng ["Engineering"]: 18
    union design, eng ["Design systems"]: 5`,
  },
  {
    id: "cynefin",
    label: "Cynefin framework",
    header: "cynefin-beta",
    use: "Sorting problems into clear, complicated, complex or chaotic domains.",
    strong: ["cynefin", "complexity", "chaotic", "complicated"],
    keywords: [
      "cynefin", "complexity", "domain", "sense", "probe", "chaotic", "complex",
      "complicated", "obvious", "uncertainty", "decision",
    ],
    phrases: ["cynefin framework", "how complex is", "sense making"],
    template: `cynefin-beta
    title Where our problems sit
    clear: Password resets
    complicated: Query optimisation
    complex: Pricing changes
    chaotic: Production outage
    confused: Roadmap for 2027`,
  },
  {
    id: "ishikawa",
    label: "Ishikawa (fishbone) diagram",
    header: "ishikawa-beta",
    use: "Root-cause analysis — categories of causes feeding one problem.",
    strong: ["ishikawa", "fishbone", "cause", "causes", "postmortem", "defect"],
    keywords: [
      "ishikawa", "fishbone", "cause", "causes", "root", "why", "defect",
      "failure", "postmortem", "incident", "quality", "contributing",
    ],
    phrases: ["root cause", "fishbone diagram", "why did it fail", "cause and effect"],
    template: `ishikawa-beta
    Late releases
        People
            Understaffed on QA
            Key reviewer on leave
        Process
            No definition of done
            Manual release steps
        Tooling
            Flaky CI
        Requirements
            Scope changes mid-sprint`,
  },
  {
    id: "swimlane",
    label: "Swimlane diagram",
    header: "swimlane-beta",
    use: "A process split by who owns each step.",
    strong: ["swimlane", "swimlanes", "lanes", "handoff", "raci"],
    keywords: [
      "swimlane", "lane", "lanes", "responsibility", "handoff", "owner",
      "department", "role", "cross", "functional", "raci",
    ],
    phrases: ["swim lane", "who does what", "cross functional process", "hand off between"],
    template: `swimlane-beta
    subgraph Customer
        report[Reports a bug]
        notified[Gets the fix]
    end
    subgraph Support
        triage[Triage ticket]
        close[Close ticket]
    end
    subgraph Engineering
        fix[Ship a fix]
    end

    report --> triage --> fix --> close --> notified`,
  },
  {
    id: "wardley",
    label: "Wardley map",
    header: "wardley-beta",
    use: "Value chain plotted against how evolved each component is.",
    strong: ["wardley", "genesis", "commodity", "strategic"],
    keywords: [
      "wardley", "value", "chain", "evolution", "commodity", "genesis",
      "strategy", "strategic", "custom", "built", "product", "market",
    ],
    phrases: ["wardley map", "value chain", "strategic map", "build vs buy"],
    template: `wardley-beta
    title Delivery platform
    anchor Customer [0.95, 0.60]
    component Checkout [0.75, 0.55]
    component Payments [0.60, 0.80]
    component Compute [0.30, 0.95]

    Customer -> Checkout
    Checkout -> Payments
    Payments -> Compute`,
  },
  {
    id: "railroad",
    label: "Railroad (syntax) diagram",
    header: "railroad-beta",
    use: "Grammar rules drawn as train tracks — language and syntax documentation.",
    strong: ["railroad", "grammar", "bnf", "ebnf", "abnf", "peg", "parser"],
    keywords: [
      "railroad", "grammar", "syntax", "bnf", "ebnf", "abnf", "peg", "parser",
      "production", "token", "terminal", "language",
    ],
    phrases: ["syntax diagram", "railroad diagram", "grammar rules"],
    template: `railroad-beta
    greeting ::= "hello" name?
    name ::= letter+
    letter ::= "a" | "b" | "c"`,
  },
  {
    id: "zenuml",
    label: "ZenUML sequence",
    header: "zenuml",
    use: "Sequence diagrams written as nested code-like calls.",
    strong: ["zenuml"],
    keywords: ["zenuml", "nested", "call", "stack", "trace", "invocation"],
    phrases: ["zenuml", "call stack", "nested calls"],
    template: `zenuml
    title Order checkout
    @Actor Customer
    @Boundary Web
    @Database DB

    Customer->Web.checkout() {
      Web->DB.reserveStock()
      Web->DB.createOrder()
      return confirmation
    }`,
  },
];

export const CATALOG_BY_ID = new Map(CATALOG.map((entry) => [entry.id, entry]));

const WORD_SPLIT = /[^a-z0-9+#]+/;

/**
 * Score every diagram type against a plain-language request.
 *
 * @param {string} text - What the user asked for.
 * @returns {{id: string, label: string, use: string, score: number, matched: string[]}[]}
 *   Every type, best score first.
 */
export function scoreDiagramTypes(text) {
  const lower = String(text || "").toLowerCase();
  const words = new Set(lower.split(WORD_SPLIT).filter(Boolean));

  const scored = CATALOG.map((entry, rank) => {
    const matched = [];
    let score = 0;

    const strong = new Set(entry.strong);
    for (const keyword of strong) {
      if (words.has(keyword)) {
        score += 3;
        matched.push(keyword);
      }
    }
    for (const keyword of entry.keywords) {
      if (!strong.has(keyword) && words.has(keyword)) {
        score += 1;
        matched.push(keyword);
      }
    }
    for (const phrase of entry.phrases) {
      if (lower.includes(phrase)) {
        score += 3;
        matched.push(phrase);
      }
    }
    // Naming the diagram outright settles it.
    if (words.has(entry.id) || lower.includes(entry.label.toLowerCase())) {
      score += 6;
      matched.push(entry.id);
    }

    return { id: entry.id, label: entry.label, use: entry.use, score, matched, rank };
  });

  // Ties break towards the more commonly useful diagram, which is CATALOG order —
  // so a request that matches nothing still offers flowchart before packet layout.
  return scored.sort((a, b) => b.score - a.score || a.rank - b.rank);
}

/**
 * Decide whether the request names a diagram type clearly enough to just render it.
 *
 * Confident when the best match scores well and clears the runner-up by a margin —
 * otherwise the caller should offer the top candidates and let the user choose.
 */
export function pickDiagramType(text, { minScore = 3, minMargin = 2 } = {}) {
  const ranked = scoreDiagramTypes(text);
  const [best, second] = ranked;
  const confident =
    best.score >= minScore && best.score - (second?.score ?? 0) >= minMargin;
  return { confident, best, ranked };
}
