import Layout from "./components/Layout"
import {useRoute} from "./lib/router"
import OverviewPage from "./pages/OverviewPage"
import HeatPage from "./pages/HeatPage"
import SequelPage from "./pages/SequelPage"
import AnimePage from "./pages/AnimePage"
import AdminPage from "./pages/AdminPage"

export default function App() {
  const {path,params}=useRoute()
  const id=/^\/anime\/(\d+)$/.exec(path)?.[1]
  return <Layout path={path}>
    {path==="/"?<OverviewPage/>:
     path==="/heat"?<HeatPage params={params}/>:
     path==="/sequel"?<SequelPage params={params}/>:
     path==="/admin"?<AdminPage/>:
     id?<AnimePage id={id}/>:<a href="#/">页面不存在，返回总览 →</a>}
  </Layout>
}