import { useTranslation } from 'react-i18next'
import { Stage } from '../components/home/Stage'
import { Explainers, Feature, Front, LiveBand, Markets, MostRead, Newsletter, Opinion } from '../components/home/Blocks'

export default function Home() {
  const { t } = useTranslation()
  return (
    <>
      <title>{`USNews7: ${t('todays7')}`}</title>
      <Stage />
      <LiveBand />
      <Markets />
      <Front />
      <Feature />
      <MostRead />
      <Opinion />
      <Explainers />
      <Newsletter />
    </>
  )
}
