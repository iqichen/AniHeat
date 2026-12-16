import { createRoot } from "react-dom/client"
import { QueryProvider } from "./app/QueryProvider"
import { CharacterProvider } from "./features/character/CharacterProvider"
import App from "./App"
import "./styles/tokens.css"
import "./styles/base.css"
import "./styles/motion.css"

createRoot(document.getElementById("root")!).render(<QueryProvider><CharacterProvider><App /></CharacterProvider></QueryProvider>)
